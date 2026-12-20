from pydantic import BaseModel


class AdemClDataMachiningDTO(BaseModel):
    feed_min: float
    feed_motion_min: float
    feed_dwell_min: float
    feed_travel_mm: float
    rapid_min: float
    rapid_travel_mm: float
    idle_min: float
    threading_min: float
    thread_travel_mm: float = 0.0
    thread_pass_count: int = 0
    adem_machine_min: float
    machine_min: float


class AdemClDataStepDTO(BaseModel):
    program_index: int
    object_index: int
    tool_position: int | None
    description: str | None
    time: AdemClDataMachiningDTO


class AdemClDataToolDTO(BaseModel):
    tool_position: int | None
    time: AdemClDataMachiningDTO


class AdemClDataIssueDTO(BaseModel):
    program_index: int
    object_index: int
    record_offset: int
    command: int
    reason: str


class AdemClDataComparisonStepDTO(BaseModel):
    object_index: int
    xml_position: int
    xml_number: str | None
    xml_object_id: str | None
    xml_cutting_min: float | None
    trajectory_feed_min: float
    delta_min: float | None


class AdemClDataComparisonDTO(BaseModel):
    xml_sha256: str
    process_position: int | None = None
    operation_position: int | None = None
    operation_number: str | None = None
    steps: list[AdemClDataComparisonStepDTO]
    unmatched_objects: list[int]
    unmatched_xml_positions: list[int]
    note: str | None = None


class AdemClDataDTO(BaseModel):
    filename: str
    sha256: str
    subprogram_sha256: str | None
    operation_number: str | None
    record_count: int
    complete: bool
    rapid_feed_mm_min: float
    spindle_start_seconds: float
    tool_change_seconds: float
    time: AdemClDataMachiningDTO
    steps: list[AdemClDataStepDTO]
    tools: list[AdemClDataToolDTO]
    issues: list[AdemClDataIssueDTO]
    comparison: AdemClDataComparisonDTO | None = None
