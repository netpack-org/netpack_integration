"""Customer sign-ups waiting for email verification.

A customer account is only created once the 6-digit code emailed to the
address is confirmed. Until then the sign-up details live here (the password
is stored hashed). The table is created automatically on startup.
"""
from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String

from database import Base


class PendingCustomerSignup(Base):
    __tablename__ = "pending_customer_signups"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    email = Column(String(150), unique=True, nullable=False, index=True)
    name = Column(String(150), nullable=False)
    phone = Column(String(50), nullable=False)
    passwordHash = Column(String(255), nullable=False)
    address1 = Column(String(255), nullable=True)
    address2 = Column(String(255), nullable=True)
    city = Column(String(100), nullable=True)
    state = Column(String(100), nullable=True)
    postcode = Column(String(50), nullable=True)
    countryId = Column(Integer, nullable=False)
    photoUrl = Column(String(500), nullable=True)

    code = Column(String(10), nullable=False)
    codeExpiresAt = Column(DateTime, nullable=False)
    failedAttempts = Column(Integer, default=0, nullable=False)
    lastSentAt = Column(DateTime, default=datetime.utcnow, nullable=False)

    createdAt = Column(DateTime, default=datetime.utcnow)
    updatedAt = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
