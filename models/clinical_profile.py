from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base


class PatientClinicalProfile(Base):
    __tablename__ = "patient_clinical_profiles"
    __table_args__ = (UniqueConstraint("patient_id", name="uq_patient_clinical_profile_patient"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    patient_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    conditions_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    allergies_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    kidney_disease: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    liver_disease: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    pregnancy_status: Mapped[str | None] = mapped_column(String(40), nullable=True)
    alcohol_use: Mapped[str | None] = mapped_column(String(40), nullable=True)
    weight_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
