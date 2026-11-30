"""Records stored in the independent document context database."""

from datetime import datetime

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.context_db import ContextBase

JSON_VALUE = JSON().with_variant(JSONB(), "postgresql")


class ContextDocument(ContextBase):
    __tablename__ = "context_documents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(36), index=True)
    filename: Mapped[str] = mapped_column(String(300))
    page_count: Mapped[int] = mapped_column(Integer)
    original_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    details: Mapped[dict] = mapped_column(JSON_VALUE, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class ContextPage(ContextBase):
    __tablename__ = "context_pages"
    __table_args__ = (
        UniqueConstraint("document_id", "page_number", name="uq_context_pages_document_number"),
        Index("ix_context_pages_document_sheet", "document_id", "sheet_key"),
        Index("ix_context_pages_document_status", "document_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("context_documents.id", ondelete="CASCADE"))
    page_number: Mapped[int] = mapped_column(Integer)
    sheet_number: Mapped[str] = mapped_column(String(50), default="")
    sheet_key: Mapped[str] = mapped_column(String(100), default="")
    title: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(20))
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    text_source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    dpi: Mapped[float] = mapped_column(Float)
    image_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    thumbnail_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    scale: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    full_text: Mapped[str] = mapped_column(Text, default="")
    details: Mapped[dict] = mapped_column(JSON_VALUE, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class ContextText(ContextBase):
    __tablename__ = "context_text"
    __table_args__ = (
        UniqueConstraint("page_id", "position", name="uq_context_text_page_position"),
        Index("ix_context_text_search", text("to_tsvector('simple', search_text)"), postgresql_using="gin")
        .ddl_if(dialect="postgresql"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    page_id: Mapped[str] = mapped_column(ForeignKey("context_pages.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    search_text: Mapped[str] = mapped_column(Text)
    box: Mapped[list | None] = mapped_column(JSON_VALUE, nullable=True)
    source: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(20), default="line")
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    block_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    line_index: Mapped[int | None] = mapped_column(Integer, nullable=True)


class ContextAsset(ContextBase):
    """Stable pointers to binary files already written by PDF rendering."""

    __tablename__ = "context_assets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("context_documents.id", ondelete="CASCADE"), index=True)
    page_id: Mapped[str | None] = mapped_column(ForeignKey("context_pages.id", ondelete="CASCADE"),
                                               nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(20))
    storage_path: Mapped[str] = mapped_column(Text)


class ContextCategory(ContextBase):
    __tablename__ = "context_categories"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(80), unique=True)


class ContextPageCategory(ContextBase):
    __tablename__ = "context_page_categories"
    __table_args__ = (Index("ix_context_page_categories_page", "page_id", "category_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    page_id: Mapped[str] = mapped_column(ForeignKey("context_pages.id", ondelete="CASCADE"))
    category_id: Mapped[str] = mapped_column(ForeignKey("context_categories.id", ondelete="CASCADE"), index=True)
    text_id: Mapped[str | None] = mapped_column(ForeignKey("context_text.id", ondelete="SET NULL"), nullable=True, index=True)
    evidence: Mapped[dict | str | None] = mapped_column(JSON_VALUE, nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)


class ContextEntity(ContextBase):
    __tablename__ = "context_entities"
    __table_args__ = (Index("ix_context_entities_document_value", "document_id", "kind", "value_key"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("context_documents.id", ondelete="CASCADE"))
    page_id: Mapped[str] = mapped_column(ForeignKey("context_pages.id", ondelete="CASCADE"), index=True)
    text_id: Mapped[str | None] = mapped_column(ForeignKey("context_text.id", ondelete="SET NULL"), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(80))
    value: Mapped[str] = mapped_column(Text)
    value_key: Mapped[str] = mapped_column(String(300))
    box: Mapped[list | None] = mapped_column(JSON_VALUE, nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    details: Mapped[dict] = mapped_column(JSON_VALUE, default=dict)


class ContextReference(ContextBase):
    __tablename__ = "context_references"
    __table_args__ = (
        Index("ix_context_references_target_sheet", "document_id", "target_sheet_key"),
        Index("ix_context_references_target_page", "document_id", "target_page_number"),
        Index("ix_context_references_target_entity", "document_id", "target_entity_kind", "target_entity_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("context_documents.id", ondelete="CASCADE"))
    source_page_id: Mapped[str] = mapped_column(ForeignKey("context_pages.id", ondelete="CASCADE"), index=True)
    text_id: Mapped[str | None] = mapped_column(ForeignKey("context_text.id", ondelete="SET NULL"), nullable=True, index=True)
    target_page_id: Mapped[str | None] = mapped_column(ForeignKey("context_pages.id", ondelete="SET NULL"), nullable=True, index=True)
    target_entity_id: Mapped[str | None] = mapped_column(ForeignKey("context_entities.id", ondelete="SET NULL"), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(80))
    target_sheet_number: Mapped[str | None] = mapped_column(String(100), nullable=True)
    target_sheet_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    target_page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    target_entity_kind: Mapped[str | None] = mapped_column(String(80), nullable=True)
    target_entity_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_entity_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    status: Mapped[str] = mapped_column(String(15), default="pending")
    label: Mapped[str | None] = mapped_column(Text, nullable=True)
    box: Mapped[list | None] = mapped_column(JSON_VALUE, nullable=True)
    evidence: Mapped[dict | str | None] = mapped_column(JSON_VALUE, nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)


class ContextChunk(ContextBase):
    """A short run of one page's text with its meaning vector (an embedding), so the chatbot can find a page by what a
    question means, not only by the words it shares with the drawing."""

    __tablename__ = "context_chunks"
    __table_args__ = (Index("ix_context_chunks_document", "document_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("context_documents.id", ondelete="CASCADE"))
    page_id: Mapped[str] = mapped_column(ForeignKey("context_pages.id", ondelete="CASCADE"), index=True)
    page_number: Mapped[int] = mapped_column(Integer)
    position: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list] = mapped_column(JSON_VALUE)
    model: Mapped[str] = mapped_column(String(60))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

