"""Download the screening models and prepare CLIP's prompt bank.

Runs during `docker build`. Every step is optional: if a download fails the bot
still works, just without that model (it falls back to NudeNet's built-in model).
"""
import os
import sys
import urllib.request

import vision

HF = "https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/main/"
FILES = {
    "nudenet-640m.onnx": "https://github.com/notAI-tech/NudeNet/releases/download/v3.4-weights/640m.onnx",
    "clip-vision.onnx": HF + "onnx/vision_model.onnx",
    "clip-text.onnx": HF + "onnx/text_model.onnx",
    "clip-tokenizer.json": HF + "tokenizer.json",
}


def fetch(name: str, url: str) -> bool:
    dst = os.path.join(vision.MODEL_DIR, name)
    if os.path.exists(dst) and os.path.getsize(dst) > 0:
        return True
    print(f"downloading {name} ...", flush=True)
    try:
        urllib.request.urlretrieve(url, dst + ".part")
        os.replace(dst + ".part", dst)
        print(f"  ok ({os.path.getsize(dst) // 1_000_000} MB)")
        return True
    except Exception as e:
        print(f"  skipped: {e}")
        if os.path.exists(dst + ".part"):
            os.remove(dst + ".part")
        return False


def main():
    os.makedirs(vision.MODEL_DIR, exist_ok=True)
    got = {name: fetch(name, url) for name, url in FILES.items()}
    if got["clip-vision.onnx"] and got["clip-text.onnx"] and got["clip-tokenizer.json"]:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        text = ort.InferenceSession(
            os.path.join(vision.MODEL_DIR, "clip-text.onnx"), providers=["CPUExecutionProvider"]
        )
        tok = Tokenizer.from_file(os.path.join(vision.MODEL_DIR, "clip-tokenizer.json"))
        vision.build_prompt_bank(text, tok, os.path.join(vision.MODEL_DIR, "clip-prompts.npz"))
        print("prompt bank ready")
    else:
        print("CLIP not available - gore/drug screening will be off")
    # The text model is only needed to build the prompt bank.
    for name in ("clip-text.onnx",):
        path = os.path.join(vision.MODEL_DIR, name)
        if os.path.exists(path):
            os.remove(path)


if __name__ == "__main__":
    sys.exit(main())
