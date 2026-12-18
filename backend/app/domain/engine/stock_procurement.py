from collections.abc import Callable
from decimal import ROUND_HALF_UP, Decimal

from app.domain.dto.procurement import (
    BarCutPatternDTO,
    OffcutUse,
    PurchaseMode,
    StockCuttingServiceDTO,
    StockLengthOfferDTO,
    StockProcurementReportDTO,
    StockProcurementTermsDTO,
    StockProcurementVariantDTO,
    StockPurchaseSelectionDTO,
)
from app.domain.engine.geometry import RoundStock

ZERO = Decimal("0")


def bar_piece_capacity(length: Decimal, pitch: Decimal, clamp: Decimal) -> int:
    return int(max(length - clamp, ZERO) // pitch)


def _offcut_use(
    remainder: Decimal, reusable_from_mm: Decimal | None, returned: bool
) -> OffcutUse | None:
    if remainder == 0:
        return None
    if not returned:
        return "supplier"
    if reusable_from_mm is None:
        return "unvalued"
    return "reuse" if remainder >= reusable_from_mm else "scrap"


def _bar_patterns(
    batch_size: int,
    length: Decimal,
    pitch: Decimal,
    reusable_from_mm: Decimal | None,
    returned: bool,
    clamp: Decimal,
) -> tuple[int, list[BarCutPatternDTO]]:
    maximum = bar_piece_capacity(length, pitch, clamp)
    if not maximum:
        return 0, []
    full, partial = divmod(batch_size, maximum)
    patterns = []
    for count, pieces in ((full, maximum), (int(partial > 0), partial)):
        if count:
            remainder = length - pitch * pieces
            free = remainder - clamp
            patterns.append(
                BarCutPatternDTO(
                    bar_count=count,
                    pieces_per_bar=pieces,
                    offcut_per_bar_mm=remainder,
                    offcut_use=_offcut_use(free, reusable_from_mm, returned),
                    free_offcut_per_bar_mm=free if clamp else None,
                )
            )
    return maximum, patterns


def _variant(
    *,
    offer: StockLengthOfferDTO,
    mode: PurchaseMode,
    batch_size: int,
    blank_length: Decimal,
    terms: StockProcurementTermsDTO,
    kg_per_mm: Decimal,
    reusable_rate: Decimal,
    round_money: Callable[[Decimal], Decimal],
    service: StockCuttingServiceDTO | None = None,
) -> StockProcurementVariantDTO | None:
    maximum: int | None = None
    patterns: list[BarCutPatternDTO] = []
    cuts = 0
    quantity = batch_size
    clamp = ZERO
    if mode != "cut_piece":
        clamp = terms.clamp_allowance_mm
        maximum, patterns = _bar_patterns(
            batch_size,
            offer.length_mm,
            blank_length + terms.saw_kerf_mm,
            terms.reusable_from_mm,
            service is None or service.returns_offcuts,
            clamp,
        )
        if not patterns:
            return None
        cuts = batch_size
        quantity = sum(pattern.bar_count for pattern in patterns)

    offcut_masses = {
        use: sum(
            (
                (row.offcut_per_bar_mm - clamp) * row.bar_count
                for row in patterns
                if row.offcut_use == use
            ),
            ZERO,
        )
        * kg_per_mm
        for use in ("reuse", "scrap", "unvalued", "supplier")
    }
    clamp_kg = clamp * quantity * kg_per_mm
    offcut_masses[
        "scrap" if service is None or service.returns_offcuts else "supplier"
    ] += clamp_kg
    reusable_kg = offcut_masses["reuse"]
    credit = round_money(reusable_kg * reusable_rate)
    purchase = round_money(offer.price * quantity) if offer.price is not None else None
    cutting_rate = service.price_per_cut if service else None
    cutting = round_money(cutting_rate * cuts) if cutting_rate is not None else None
    total = None
    if purchase is not None and (service is None or cutting is not None):
        total = purchase + (cutting or ZERO) - credit
    return StockProcurementVariantDTO(
        selection=StockPurchaseSelectionDTO(mode=mode, length_mm=offer.length_mm),
        quantity=quantity,
        max_pieces_per_bar=maximum,
        cuts=cuts,
        patterns=patterns,
        purchased_kg=offer.length_mm * quantity * kg_per_mm,
        kerf_kg=cuts * terms.saw_kerf_mm * kg_per_mm,
        offcut_kg=sum(offcut_masses.values(), ZERO),
        reusable_kg=reusable_kg,
        scrap_offcut_kg=offcut_masses["scrap"],
        clamp_kg=clamp_kg,
        price=offer.price,
        purchase_cost=purchase,
        cutting_price=cutting_rate,
        cutting_cost=cutting,
        reusable_rate=reusable_rate,
        reusable_credit=credit,
        total_cost=total,
        supplier_url=offer.supplier_url,
        cutting_service_url=service.supplier_url if service else None,
    )


def plan_stock_procurement(
    stock: RoundStock,
    terms: StockProcurementTermsDTO,
    selected: StockPurchaseSelectionDTO | None,
    *,
    batch_size: int,
    density: Decimal,
    material_rate: Decimal,
    round_money: Callable[[Decimal], Decimal],
) -> StockProcurementReportDTO:
    assert stock.assortment_id is not None
    part_length = Decimal(str(stock.part_length_mm)).quantize(
        Decimal("0.001"), rounding=ROUND_HALF_UP
    )
    facing = Decimal(str(stock.facing_allowance_mm))
    blank_length = part_length + facing
    kg_per_mm = Decimal(str(stock.volume_mm3(1))) * density / 1_000_000
    offers: list[
        tuple[PurchaseMode, StockLengthOfferDTO, StockCuttingServiceDTO | None]
    ] = [
        ("bar", offer, None)
        for offer in sorted(terms.bars, key=lambda offer: offer.length_mm)
    ]
    if terms.cutting_service is not None:
        offers.extend(
            ("bar_with_cutting", offer, terms.cutting_service)
            for _, offer, _ in offers.copy()
        )
    offers.extend(
        ("cut_piece", offer, None)
        for offer in terms.cut_pieces
        if offer.length_mm == blank_length
    )
    variants = [
        variant
        for mode, offer, service in offers
        if (
            variant := _variant(
                offer=offer,
                mode=mode,
                batch_size=batch_size,
                blank_length=blank_length,
                terms=terms,
                kg_per_mm=kg_per_mm,
                reusable_rate=material_rate,
                round_money=round_money,
                service=service,
            )
        )
        is not None
    ]
    return StockProcurementReportDTO(
        assortment_id=stock.assortment_id,
        part_length_mm=part_length,
        facing_allowance_mm=facing,
        blank_length_mm=blank_length,
        saw_kerf_mm=terms.saw_kerf_mm,
        clamp_allowance_mm=terms.clamp_allowance_mm,
        reusable_from_mm=terms.reusable_from_mm,
        selected=selected,
        variants=variants,
    )
