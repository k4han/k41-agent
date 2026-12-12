from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, true

from agent.shared.infrastructure.db import BaseModel, utcnow


class BotSettings(BaseModel):
    __tablename__ = "bot_settings"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    platform = Column(String(50), nullable=False)
    enabled = Column(Boolean, default=True, nullable=False)
    config_json = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class CustomWebhook(BaseModel):
    __tablename__ = "custom_webhooks"

    public_id = Column(String(36), nullable=False, unique=True)
    admin_id = Column(Integer, ForeignKey("admin_credentials.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    platform = Column(String(50), nullable=False)
    channel_id = Column(String(255), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True, server_default=true())
    secret_digest = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class WebhookChat(BaseModel):
    __tablename__ = "webhook_chats"
    __table_args__ = (UniqueConstraint("identity_id", "channel_id"),)

    identity_id = Column(Integer, ForeignKey("user_identities.id", ondelete="CASCADE"), nullable=False)
    channel_id = Column(String(255), nullable=False)
    name = Column(String(255), nullable=False)


__all__ = ["BotSettings", "CustomWebhook", "WebhookChat"]
