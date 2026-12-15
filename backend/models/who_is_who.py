"""
Who is Who models (migration 113) — the EU interinstitutional directory.

`WhoIsWhoDepartment` — one row per organisational unit (DG / directorate / unit).
`WhoIsWhoOfficial`   — one row per named official (name + position + department).
Ingested by scripts/sync_who_is_who.py from the EU SPARQL endpoint.
"""

from sqlalchemy import Column, Date, FetchedValue, String, Text, DateTime, Integer, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.sql import func
import uuid

from core.database import Base


class WhoIsWhoDepartment(Base):
    __tablename__ = "who_is_who_departments"
    __table_args__ = (UniqueConstraint("dept_key", name="who_is_who_departments_dept_key_unique"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    dept_key = Column(Text, nullable=False)
    mnemonic = Column(Text, index=True)
    name = Column(Text, nullable=False)
    institution_uri = Column(Text)
    official_count = Column(Integer, default=0)
    public_url = Column(Text)
    body_txt = Column(Text)
    body_html = Column(Text)
    first_seen = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    fetched_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    # Migration 328: the unit's own URI (the key since 15 Dec 2026), parent, type, names, contacts.
    org_uri = Column(Text)
    parent_uri = Column(Text)
    parent_id = Column(UUID(as_uuid=True))
    unit_type = Column(Text)
    unit_type_code = Column(Text)
    names = Column(JSONB(none_as_null=True))     # no value is SQL NULL, never JSON null
    contact = Column(JSONB(none_as_null=True))
    content_updated_at = Column(DateTime(timezone=True), server_default=FetchedValue(), server_onupdate=FetchedValue())
    removed_at = Column(DateTime(timezone=True))


class WhoIsWhoOfficial(Base):
    __tablename__ = "who_is_who_officials"
    __table_args__ = (UniqueConstraint("official_key", name="who_is_who_officials_official_key_unique"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    official_key = Column(Text, nullable=False)
    name = Column(Text, nullable=False)
    honorific = Column(Text)
    position = Column(Text, index=True)
    department = Column(Text, index=True)
    mnemonic = Column(Text, index=True)
    institution_uri = Column(Text)
    person_uri = Column(Text)
    public_url = Column(Text)
    body_txt = Column(Text)
    body_html = Column(Text)
    first_seen = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    fetched_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    # Migration 234: content change time (trigger ignores fetched_at) and departure time.
    content_updated_at = Column(DateTime(timezone=True), server_default=FetchedValue(), server_onupdate=FetchedValue())
    removed_at = Column(DateTime(timezone=True))
    # Migration 328: the post itself (membership), its unit, and what the EU publishes about it.
    membership_uri = Column(Text)
    org_uri = Column(Text)
    department_id = Column(UUID(as_uuid=True))
    start_date = Column(Date)
    description = Column(Text)
    role = Column(Text)
    position_status = Column(Text)
    contact = Column(JSONB(none_as_null=True))
