from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text

from database import Base


class ShipmentAmendment(Base):
    """One "Amend Shipment" made by staff after the enquiry was pushed to shipment:
    who, when, and each changed field as old -> new (JSON list)."""
    __tablename__ = "shipment_amendments"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    enquiryId = Column(Integer, ForeignKey("enquiries.id", ondelete="CASCADE"), nullable=False, index=True)
    userId = Column(Integer, ForeignKey("users.id"), nullable=True)
    userName = Column(String(150), nullable=True)
    changes = Column(Text, nullable=False)  # [{"field": "...", "old": "...", "new": "..."}]
    createdAt = Column(DateTime, default=datetime.utcnow, nullable=False)
