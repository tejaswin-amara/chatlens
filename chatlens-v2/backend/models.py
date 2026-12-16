from pgvector.sqlalchemy import Vector
from sqlalchemy import Column, Index, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        Index("idx_chat_timestamp", "chat_name", "timestamp"),
        Index("ux_messages_content_hash", "content_hash", unique=True),
        Index(
            "idx_messages_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    platform = Column(String)
    chat_name = Column(String, index=True)
    sender = Column(String)
    timestamp = Column(String, index=True)
    text = Column(Text)
    reply_to = Column(String, nullable=True)
    forwarded_from = Column(String, nullable=True)
    embedding = Column(Vector(768), nullable=True)
    content_hash = Column(String, nullable=True)
