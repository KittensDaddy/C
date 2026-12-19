"""One external-radio operation at a time, shared by LCD and phone callers."""
import threading

# Reentrant because an engine run can perform its own discovery scan.
radio_lock = threading.RLock()
