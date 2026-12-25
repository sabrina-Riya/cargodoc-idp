"""Shared Pydantic v2 models. Missing information stays None; nothing is invented."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

Confidence = Annotated[float, Field(ge=0, le=1)]
Amount = Annotated[Decimal, Field(max_digits=18, decimal_places=6)]
Quantity = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=6)]
BBox = tuple[float, float, float, float]  # x0, y0, x1, y1 in PDF points, top-left origin


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TextBlock(StrictModel):
    text: str
    bbox: BBox
    source: Literal["digital", "ocr"]
    confidence: Optional[Confidence] = None  # None for digital text


class PageContent(StrictModel):
    page_number: int = Field(ge=1)
    width: float
    height: float
    is_scanned: bool
    text_blocks: list[TextBlock] = Field(default_factory=list)
    image_png: Optional[bytes] = Field(default=None, repr=False, exclude=True)
    image_scale: Optional[float] = Field(default=None, gt=0)  # pixels per point
    ocr_applied: bool = False
    warnings: list[str] = Field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(block.text for block in self.text_blocks)


class Extracted(StrictModel):
    """Base for extracted records: confidence is keyed by field name."""
    field_confidence: dict[str, Confidence] = Field(default_factory=dict)
    field_sources: dict[str, str] = Field(default_factory=dict)  # field -> block id

    @model_validator(mode="after")
    def check_confidence_keys(self):
        unknown = set(self.field_confidence) - set(type(self).model_fields)
        if unknown:
            raise ValueError(f"confidence given for unknown fields: {sorted(unknown)}")
        return self


class InvoiceLineItem(Extracted):
    description: Optional[str] = None
    product_code: Optional[str] = None
    hs_code: Optional[str] = None
    quantity: Optional[Quantity] = None
    unit: Optional[str] = None
    unit_price: Optional[Amount] = None
    line_total: Optional[Amount] = None


class InvoiceExtraction(Extracted):
    invoice_number: Optional[str] = None
    invoice_date: Optional[dt.date] = None
    seller_name: Optional[str] = None
    buyer_name: Optional[str] = None
    currency: Optional[str] = Field(default=None, pattern=r"^[A-Z]{3}$")
    incoterms: Optional[str] = None
    line_items: list[InvoiceLineItem] = Field(default_factory=list)
    subtotal: Optional[Amount] = None
    tax_amount: Optional[Amount] = None
    freight_amount: Optional[Amount] = None
    discount_amount: Optional[Quantity] = None
    total_amount: Optional[Amount] = None


class PackingLineItem(Extracted):
    description: Optional[str] = None
    product_code: Optional[str] = None
    quantity: Optional[Quantity] = None
    unit: Optional[str] = None
    package_count: Optional[int] = Field(default=None, ge=0)
    net_weight_kg: Optional[Quantity] = None
    gross_weight_kg: Optional[Quantity] = None


class PackingListExtraction(Extracted):
    packing_list_number: Optional[str] = None
    packing_date: Optional[dt.date] = None
    invoice_reference: Optional[str] = None
    shipper_name: Optional[str] = None
    consignee_name: Optional[str] = None
    line_items: list[PackingLineItem] = Field(default_factory=list)
    total_packages: Optional[int] = Field(default=None, ge=0)
    total_net_weight_kg: Optional[Quantity] = None
    total_gross_weight_kg: Optional[Quantity] = None