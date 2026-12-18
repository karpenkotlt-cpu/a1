import enum


class MaterialProfile(enum.StrEnum):
    ROD = "ROD"
    PLATE = "PLATE"
    TUBE = "TUBE"
    HEXAGON = "HEXAGON"


class MachineType(enum.StrEnum):
    TURNING_CNC = "TURNING_CNC"
    TURNING_CONVENTIONAL = "TURNING_CONVENTIONAL"
    MILLING_3AXIS = "MILLING_3AXIS"
    MILLING_5AXIS = "MILLING_5AXIS"
    DRILLING = "DRILLING"
    GRINDING = "GRINDING"
    WEDM = "WEDM"
    BANDSAW = "BANDSAW"
    GEAR_CUTTING = "GEAR_CUTTING"
    KEYWAY = "KEYWAY"
    LASER = "LASER"
    PRESS_BRAKE = "PRESS_BRAKE"
    WELDING_POST = "WELDING_POST"
    TAPPING = "TAPPING"
    EDM_DRILLING = "EDM_DRILLING"
    GEAR_CUTTING_ATTACHMENT = "GEAR_CUTTING_ATTACHMENT"


class OperationType(enum.StrEnum):
    TURNING = "TURNING"
    MILLING = "MILLING"
    DRILLING = "DRILLING"
    TAPPING = "TAPPING"
    GRINDING = "GRINDING"
    WEDM = "WEDM"
    SAWING = "SAWING"
    INSPECTION = "INSPECTION"
    FINISHING = "FINISHING"


class CoefficientType(enum.StrEnum):
    TOLERANCE = "TOLERANCE"
    ROUGHNESS = "ROUGHNESS"
    SLENDERNESS = "SLENDERNESS"
    GEOMETRY = "GEOMETRY"
    # MODEL-режим: наценка наладки при фичах вне главных осей (4/5-я ось
    # или синусные тиски); строка DEFAULT, отсутствие = множитель 1.0
    SETUP_5AXIS = "SETUP_5AXIS"
    # Стадия 1 (венец без объявления чертежа): угол профиля исходного контура
    # в градусах; строка DEFAULT, отсутствие = 20° по ГОСТ 13755-81
    GEAR_PRESSURE_ANGLE = "GEAR_PRESSURE_ANGLE"


class CooperationServiceType(enum.StrEnum):
    HEAT_TREATMENT = "HEAT_TREATMENT"
    GALVANIZING = "GALVANIZING"
    ANODIZING = "ANODIZING"
    LASER_CUT = "LASER_CUT"
    PAINTING = "PAINTING"


class PriceUnit(enum.StrEnum):
    KG = "KG"
    DM2 = "DM2"
    METER = "METER"
    PIECE = "PIECE"


class AdemPackageStatus(enum.StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    RETIRED = "retired"
