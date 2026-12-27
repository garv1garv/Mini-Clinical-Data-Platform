"""Privacy module: HMAC pseudonymization, date shifting, allowlisting, and leak canary."""

from src.privacy.deidentify import (
    LeakCanaryError,
    PrivacyStats,
    apply_privacy,
    calendar_age,
    hmac_token,
    load_or_create_secret,
    patient_date_shift_days,
    scan_text_for_leaks,
)

__all__ = [
    "LeakCanaryError",
    "PrivacyStats",
    "apply_privacy",
    "calendar_age",
    "hmac_token",
    "load_or_create_secret",
    "patient_date_shift_days",
    "scan_text_for_leaks",
]
