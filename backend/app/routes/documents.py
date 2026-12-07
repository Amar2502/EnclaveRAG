"""Document vault routes: upload ceiling guard, Neon S3 previews, layer moves, atomic delete."""

import hashlib
from pathlib import Path
import uuid

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import AuthContext, get_current_tenant_db, get_current_user
from app.core.storage import get_storage
from app.db.models import AuditLog, Document, Layer
from app.ingestion.parser import detect_file_type
from app.ingestion.pipeline import process_document_ingestion
from app.ingestion.qdrant_store import (
    delete_document_from_qdrant,
    update_document_layer_in_qdrant,
)
from app.schemas.documents import (
    DocumentLayerMoveRequest,
    DocumentPreviewResponse,
    DocumentResponse,
)

router = APIRouter(prefix="/documents", tags=["documents"])

_MAX_FILE_BYTES = 25 * 1024 * 1024  # 25 MB


def _to_doc_response(doc: Document, layer: Layer) -> DocumentResponse:
    return DocumentResponse(
        id=doc.id,
        title=doc.title,
        file_type=doc.file_type,
        layer_id=layer.id,
        layer_name=layer.name,
        layer_rank=layer.rank,
        chunk_count=doc.chunk_count,
        status=doc.status,
        error_message=doc.error_message,
        uploaded_by=doc.uploaded_by,
        created_at=doc.created_at,
    )


async def _get_accessible_doc_and_layer(
    db: AsyncSession,
    auth: AuthContext,
    doc_id: uuid.UUID,
) -> tuple[Document, Layer]:
    """Fetch a document only if it exists in this tenant AND within allowed_layer_ids."""
    res = await db.execute(
        select(Document, Layer)
        .join(Layer, Document.layer_id == Layer.id)
        .where(
            Document.id == doc_id,
            Document.tenant_id == auth.tenant_id,
            Document.layer_id.in_(auth.allowed_layer_ids),
        )
    )
    row = res.one_or_none()
    if row is None:
        # Never reveal whether an upper-layer document exists.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")
    return row[0], row[1]


@router.post("/upload", response_model=DocumentResponse, status_code=status.HTTP_201_CREATED)
async def upload_document(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    layer_id: uuid.UUID = Form(...),
    title: str | None = Form(default=None),
    auth: AuthContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> DocumentResponse:
    """Upload a document into a security layer <= user's own rank and start ingestion."""
    raw_filename = Path(file.filename or "document.txt").name
    try:
        file_type = detect_file_type(raw_filename)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    target_layer = (
        await db.execute(
            select(Layer).where(Layer.id == layer_id, Layer.tenant_id == auth.tenant_id)
        )
    ).scalar_one_or_none()
    if target_layer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target layer not found.")

    # Upload Ceiling Guard: lower layers cannot write into upper layers.
    if target_layer.rank > auth.layer_rank:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You cannot upload documents to a layer higher than your own clearance.",
        )

    data = await file.read()
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")
    if len(data) > _MAX_FILE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="File exceeds 25 MB upload limit.",
        )

    doc_id = uuid.uuid4()
    storage_key = f"{auth.tenant_id}/{doc_id}/{raw_filename}"
    checksum = hashlib.sha256(data).hexdigest()

    storage = get_storage()
    await storage.upload_bytes(
        key=storage_key,
        data=data,
        content_type=file.content_type or "application/octet-stream",
    )

    doc = Document(
        id=doc_id,
        tenant_id=auth.tenant_id,
        layer_id=target_layer.id,
        uploaded_by=auth.user_id,
        title=(title.strip() if title else raw_filename),
        file_type=file_type,
        storage_key=storage_key,
        checksum_sha256=checksum,
        chunk_count=0,
        status="PENDING",
    )
    db.add(doc)
    db.add(
        AuditLog(
            tenant_id=auth.tenant_id,
            user_id=auth.user_id,
            user_layer_id=auth.layer_id,
            action="UPLOAD",
            retrieved_doc_ids=[str(doc_id)],
        )
    )
    await db.flush()

    background_tasks.add_task(
        process_document_ingestion,
        tenant_id=auth.tenant_id,
        doc_id=doc_id,
        filename=raw_filename,
    )
    return _to_doc_response(doc, target_layer)


@router.get("", response_model=list[DocumentResponse])
async def list_documents(
    auth: AuthContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> list[DocumentResponse]:
    """List documents visible at or below the authenticated user's layer."""
    res = await db.execute(
        select(Document, Layer)
        .join(Layer, Document.layer_id == Layer.id)
        .where(
            Document.tenant_id == auth.tenant_id,
            Document.layer_id.in_(auth.allowed_layer_ids),
        )
        .order_by(Document.created_at.desc())
    )
    return [_to_doc_response(doc, layer) for doc, layer in res.all()]


@router.get("/{doc_id}", response_model=DocumentResponse)
async def get_document(
    doc_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> DocumentResponse:
    """Get metadata and ingestion status for an authorized document."""
    doc, layer = await _get_accessible_doc_and_layer(db, auth, doc_id)
    return _to_doc_response(doc, layer)


@router.get("/{doc_id}/preview-url", response_model=DocumentPreviewResponse)
async def get_document_preview_url(
    doc_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> DocumentPreviewResponse:
    """Generate a 60-second signed Neon S3 URL after verifying user layer clearance."""
    doc, _ = await _get_accessible_doc_and_layer(db, auth, doc_id)
    storage = get_storage()
    signed_url = await storage.generate_presigned_url(doc.storage_key, expires_seconds=60)
    return DocumentPreviewResponse(
        doc_id=doc.id,
        url=signed_url,
        storage_mode="s3" if storage.is_s3 else "local",
    )


@router.patch("/{doc_id}/layer", response_model=DocumentResponse)
async def move_document_layer(
    doc_id: uuid.UUID,
    body: DocumentLayerMoveRequest,
    auth: AuthContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> DocumentResponse:
    """Promote or demote a document to another allowed layer with zero re-embedding."""
    doc, _ = await _get_accessible_doc_and_layer(db, auth, doc_id)

    new_layer = (
        await db.execute(
            select(Layer).where(Layer.id == body.layer_id, Layer.tenant_id == auth.tenant_id)
        )
    ).scalar_one_or_none()
    if new_layer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target layer not found.")
    if new_layer.rank > auth.layer_rank and auth.role not in {"ORG_OWNER", "ADMIN"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot move a document above your own clearance layer.",
        )

    doc.layer_id = new_layer.id
    await update_document_layer_in_qdrant(
        tenant_id=auth.tenant_id,
        doc_id=doc.id,
        new_layer_id=new_layer.id,
    )
    db.add(
        AuditLog(
            tenant_id=auth.tenant_id,
            user_id=auth.user_id,
            user_layer_id=auth.layer_id,
            action="DOC_LAYER_CHANGE",
            retrieved_doc_ids=[str(doc.id)],
        )
    )
    await db.flush()
    return _to_doc_response(doc, new_layer)


@router.delete("/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    doc_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_current_tenant_db),
) -> Response:
    """Atomically purge a document across Qdrant, Neon S3, and Neon Postgres."""
    doc, _ = await _get_accessible_doc_and_layer(db, auth, doc_id)
    storage_key = doc.storage_key

    await delete_document_from_qdrant(tenant_id=auth.tenant_id, doc_id=doc.id)
    await get_storage().delete_object(storage_key)

    await db.delete(doc)
    db.add(
        AuditLog(
            tenant_id=auth.tenant_id,
            user_id=auth.user_id,
            user_layer_id=auth.layer_id,
            action="DELETE",
            retrieved_doc_ids=[str(doc_id)],
        )
    )
    await db.flush()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
