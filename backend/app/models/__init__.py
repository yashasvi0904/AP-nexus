"""Import every model so `Base.metadata` is complete (used by Alembic and create_all)."""
from app.models.audit import AuditLog
from app.models.documents import ExtractionResult, InvoiceDocument, ProcessingJob
from app.models.invoice import (
    DuplicateMatch,
    Invoice,
    InvoiceCheck,
    InvoiceItem,
    PoAllocation,
    ReconciliationResult,
)
from app.models.master import (
    GoodsReceipt,
    GoodsReceiptItem,
    PoItem,
    PurchaseOrder,
    SystemConfiguration,
    TaxReference,
    User,
    Vendor,
)
from app.models.review import ExceptionMemory, ExceptionMemoryUsage, HumanReview, ReviewTask, VendorCommunication

__all__ = [
    "AuditLog",
    "DuplicateMatch",
    "ExceptionMemory",
    "ExceptionMemoryUsage",
    "ExtractionResult",
    "GoodsReceipt",
    "GoodsReceiptItem",
    "HumanReview",
    "Invoice",
    "InvoiceCheck",
    "InvoiceDocument",
    "InvoiceItem",
    "PoAllocation",
    "PoItem",
    "ProcessingJob",
    "PurchaseOrder",
    "ReconciliationResult",
    "ReviewTask",
    "SystemConfiguration",
    "TaxReference",
    "User",
    "Vendor",
    "VendorCommunication",
]
