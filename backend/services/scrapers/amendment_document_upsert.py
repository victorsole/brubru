"""Store one amendment_documents row, without ON CONFLICT (27 Dec 2026).

A draft opinion (PA) and the opinion adopted from it (AD) carry the SAME PE number, so a document is
the pair (pe_reference, document_type); migration 380 makes that pair the unique key. Looking the
row up and then writing it works both before and after that migration, so code and schema can be
deployed in either order.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from models.mep_amendment import AmendmentDocument

_OPINIONS = ("AD", "PA")


def upsert_document(db: Session, values: dict, changes: dict, keep_if_none: tuple = ()) -> None:
    """Insert `values`, or apply `changes` to the row already holding this document. A column named
    in `keep_if_none` keeps its stored value when the new one is None."""
    pe, kind = values["pe_reference"], values["document_type"]
    query = db.query(AmendmentDocument).filter(AmendmentDocument.pe_reference == pe)
    row = query.filter(AmendmentDocument.document_type == kind).first()
    if row is None and kind not in _OPINIONS:        # as before: one amendment document per PE number
        row = query.filter(AmendmentDocument.document_type.notin_(_OPINIONS)).first()
    if row is None:
        db.add(AmendmentDocument(**values))
    else:
        for column, value in changes.items():
            if not (value is None and column in keep_if_none):
                setattr(row, column, value)
    db.flush()
