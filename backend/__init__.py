import os

# PyMuPDF 帶進來的 onnxruntime 預設會把使用資訊送到微軟；自架的網站不該自己往外連。要放在任何 import 之前
os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")
