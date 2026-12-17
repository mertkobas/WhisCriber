"""Process-wide settings that must be in place before ML libraries load.

Privacy: participant data never leaves the machine and there is no telemetry.
pyannote.audio 4 sends usage metrics to otel.pyannote.ai unless this variable
is "false" *when it is first imported*, so we force it here (not setdefault).
"""

import os
import warnings

os.environ["PYANNOTE_METRICS_ENABLED"] = "false"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
os.environ["DO_NOT_TRACK"] = "1"

# torchcodec is not used (WhisperX hands audio to pyannote in memory); its
# import-time warning about FFmpeg DLLs is noise.
warnings.filterwarnings("ignore", message=r"(?s).*torchcodec is not installed correctly")
# Harmless pyannote warnings on every run.
warnings.filterwarnings("ignore", message=r"(?s).*TensorFloat-32 \(TF32\) has been disabled")
warnings.filterwarnings("ignore", message=r"(?s).*degrees of freedom is <= 0")
