"""Pydantic schemas for MemGuard configuration."""

from __future__ import annotations

from pydantic import BaseModel, Field, model_validator


class MonitorConfig(BaseModel):
    """Sampling and responsiveness probe parameters."""

    sample_interval_sec: float = Field(default=1.0, gt=0.05, le=60.0)
    top_processes_count: int = Field(default=10, ge=1, le=50)
    stutter_threshold_ms: float = Field(default=200.0, gt=0.0)
    timer_probe_interval_ms: float = Field(default=200.0, ge=20.0, le=1000.0)


class PressureWeightsConfig(BaseModel):
    """Normalized component weights for the 0-100 pressure score."""

    available_ram: float = Field(default=0.30, ge=0.0, le=1.0)
    commit_charge: float = Field(default=0.25, ge=0.0, le=1.0)
    pages_input: float = Field(default=0.30, ge=0.0, le=1.0)
    pagefile_swap: float = Field(default=0.15, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_sum(self) -> PressureWeightsConfig:
        total = self.available_ram + self.commit_charge + self.pages_input + self.pagefile_swap
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"Pressure weights must sum to 1.0, got {total:.6f}")
        return self


class PressureThresholdsConfig(BaseModel):
    """Ramp bounds and EWMA smoothing factor for pressure score components."""

    available_mb_high: float = Field(default=2500.0, gt=0.0)
    available_mb_low: float = Field(default=500.0, ge=0.0)
    commit_ratio_low: float = Field(default=0.65, ge=0.0, le=1.0)
    commit_ratio_high: float = Field(default=0.95, ge=0.0, le=1.5)
    pages_input_low: float = Field(default=20.0, ge=0.0)
    pages_input_high: float = Field(default=500.0, gt=0.0)
    pagefile_pct_low: float = Field(default=25.0, ge=0.0, le=100.0)
    pagefile_pct_high: float = Field(default=80.0, ge=0.0, le=100.0)
    pages_output_low: float = Field(default=20.0, ge=0.0)
    pages_output_high: float = Field(default=300.0, gt=0.0)
    ewma_alpha: float = Field(default=0.40, gt=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_ranges(self) -> PressureThresholdsConfig:
        if self.available_mb_high <= self.available_mb_low:
            raise ValueError("available_mb_high must be greater than available_mb_low")
        if self.commit_ratio_high <= self.commit_ratio_low:
            raise ValueError("commit_ratio_high must be greater than commit_ratio_low")
        if self.pages_input_high <= self.pages_input_low:
            raise ValueError("pages_input_high must be greater than pages_input_low")
        if self.pagefile_pct_high <= self.pagefile_pct_low:
            raise ValueError("pagefile_pct_high must be greater than pagefile_pct_low")
        if self.pages_output_high <= self.pages_output_low:
            raise ValueError("pages_output_high must be greater than pages_output_low")
        return self


class PressureConfig(BaseModel):
    """Composite pressure scoring configuration."""

    weights: PressureWeightsConfig = Field(default_factory=PressureWeightsConfig)
    thresholds: PressureThresholdsConfig = Field(default_factory=PressureThresholdsConfig)


class ActivityConfig(BaseModel):
    """Thresholds for process idleness and I/O busy detection."""

    io_busy_bytes_per_sec: float = Field(default=524288.0, ge=0.0)
    min_throttle_working_set_mb: float = Field(default=40.0, ge=0.0)
    process_idle_grace_sec: float = Field(default=30.0, ge=0.0)
    per_app_idle_grace_sec: dict[str, float] = Field(
        default_factory=lambda: {"Code.exe": 150.0}
    )
    trim_idle_sec: float = Field(default=180.0, ge=0.0)
    trim_min_working_set_mb: float = Field(default=80.0, ge=1.0)
    trim_cooldown_sec: float = Field(default=180.0, ge=10.0)
    max_trims_per_tick: int = Field(default=2, ge=1, le=20)
    suspend_idle_sec: float = Field(default=600.0, ge=30.0)


class PolicyConfig(BaseModel):
    """Hysteresis bands and escalation parameters."""

    elevated_enter: float = Field(default=55.0, ge=0.0, le=100.0)
    elevated_exit: float = Field(default=45.0, ge=0.0, le=100.0)
    high_enter: float = Field(default=70.0, ge=0.0, le=100.0)
    high_exit: float = Field(default=60.0, ge=0.0, le=100.0)
    critical_enter: float = Field(default=85.0, ge=0.0, le=100.0)
    critical_exit: float = Field(default=75.0, ge=0.0, le=100.0)
    enter_dwell_sec: float = Field(default=3.0, ge=0.0)
    exit_dwell_sec: float = Field(default=8.0, ge=0.0)
    target_memory_priority: int = Field(default=2, ge=1, le=5)

    @model_validator(mode="after")
    def validate_bands(self) -> PolicyConfig:
        if not (self.elevated_exit < self.elevated_enter <= self.high_enter <= self.critical_enter):
            raise ValueError("Policy enter thresholds must be ordered and above elevated_exit")
        if self.high_exit >= self.high_enter or self.critical_exit >= self.critical_enter:
            raise ValueError("Exit thresholds must be strictly below their enter thresholds")
        return self


class SafetyConfig(BaseModel):
    """Process protection rules."""

    whitelist: list[str] = Field(
        default_factory=lambda: [
            "System",
            "Idle",
            "Registry",
            "Memory Compression",
            "smss.exe",
            "csrss.exe",
            "wininit.exe",
            "services.exe",
            "lsass.exe",
            "svchost.exe",
            "dwm.exe",
            "explorer.exe",
            "MsMpEng.exe",
            "NisSrv.exe",
            "SecurityHealthService.exe",
            "audiodg.exe",
            "SearchIndexer.exe",
            "SearchHost.exe",
            "ShellHost.exe",
            "ShellExperienceHost.exe",
            "StartMenuExperienceHost.exe",
            "TextInputHost.exe",
            "taskhostw.exe",
            "RuntimeBroker.exe",
            "ctfmon.exe",
            "fontdrvhost.exe",
            "WindowsTerminal.exe",
            "OpenConsole.exe",
            "conhost.exe",
            "agy.exe",
            "steam.exe",
        ]
    )
    memory_priority_only: list[str] = Field(
        default_factory=lambda: ["Zalo.exe", "ZaloCall.exe"]
    )
    terminal_hosts: list[str] = Field(
        default_factory=lambda: [
            "WindowsTerminal.exe",
            "OpenConsole.exe",
            "conhost.exe",
            "powershell.exe",
            "pwsh.exe",
            "cmd.exe",
            "wsl.exe",
            "bash.exe",
        ]
    )
    blacklist: list[str] = Field(default_factory=list)


class ExperimentalConfig(BaseModel):
    """Opt-in experimental features disabled by default."""

    enable_process_suspend: bool = False
    suspend_whitelist: list[str] = Field(default_factory=list)


class BrowserConfig(BaseModel):
    """Phase 3 browser extension tab-discard policy configuration."""

    enable_tab_discard: bool = True
    tab_idle_sec: float = Field(default=120.0, ge=10.0)
    max_discards_per_tick: int = Field(default=2, ge=1, le=20)
    discard_cooldown_sec: float = Field(default=20.0, ge=1.0)
    discard_min_commit_pct: float = Field(default=85.0, ge=0.0, le=100.0)
    protected_url_schemes: list[str] = Field(
        default_factory=lambda: [
            "chrome",
            "edge",
            "coccoc",
            "brave",
            "about",
            "devtools",
            "chrome-extension",
        ]
    )
    protected_domains: list[str] = Field(default_factory=list)


class BenchConfig(BaseModel):
    """Benchmark runner defaults."""

    output_dir: str = "benchmarks/baseline/system_managed"
    default_duration_sec: int = Field(default=120, ge=5)
    scenario_c_duration_sec: int = Field(default=600, ge=10)
    flush_every_samples: int = Field(default=5, ge=1)


class LoggingConfig(BaseModel):
    """Log file location defaults."""

    log_dir: str = "logs"


class MemGuardConfig(BaseModel):
    """Root configuration object for MemGuard."""

    monitor: MonitorConfig = Field(default_factory=MonitorConfig)
    pressure: PressureConfig = Field(default_factory=PressureConfig)
    activity: ActivityConfig = Field(default_factory=ActivityConfig)
    policy: PolicyConfig = Field(default_factory=PolicyConfig)
    safety: SafetyConfig = Field(default_factory=SafetyConfig)
    experimental: ExperimentalConfig = Field(default_factory=ExperimentalConfig)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    bench: BenchConfig = Field(default_factory=BenchConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
