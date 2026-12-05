"""Download the screening models and prepare CLIP's prompt bank.

Runs during `docker build`. Every step is optional: if a download fails the bot
still works, just without that model (it falls back to NudeNet's built-in model).
"""
import hashlib
import os
import sys
import urllib.request

import vision

# Pinned to exact revisions and checksums: a changed or tampered file is rejected.
CLIP = "https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/6b7c523703ae26e39be4b03774966f8571c7f523/"
MARQO = "https://huggingface.co/KanariKanaru/nsfw-image-detection-384-onnx/resolve/8edc47eedf74b30fd379673bc202fe3b754b1538/"
FILES = {
    # name: (url, sha256 or None)
    # NudeNet's official 640m weights (GitHub release v3.4-weights), mirrored on Hugging Face.
    # The same checksum is published by two independent mirrors.
    "nudenet-640m.onnx": (
        "https://huggingface.co/SimonJoz/nudenet/resolve/2b20805bd4ab2a9edbbb99fa862f68411c00286a/640m.onnx",
        "04fe3d77980780c1f8297dc6d7f942fd5b3abe6942a188f742a85241e4f634eb"),
    "nsfw-classifier.onnx": (
        MARQO + "model.onnx", "e9350e576608afe4b57a089ffeb0ebafa1389cdcea4882dd61df28c45f1c24d2"),
    "clip-vision.onnx": (
        CLIP + "onnx/vision_model.onnx", "fd6e1402a588279d1723c7534d4bcba5bc0b14b47dfab0e46f8c47b8270d7d40"),
    "clip-text.onnx": (
        CLIP + "onnx/text_model.onnx", "3f6571f5bad13a97c469c1622e1cfc4d9aef78b79fdbfcff804ca357bfada8cc"),
    "clip-tokenizer.json": (
        CLIP + "tokenizer.json", "f7f3b7af117d467b58374797691a6438d3e6b9e9cef800dfd5dced7f697a90cd"),
}


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


MIN_BYTES = 100_000  # anything smaller is an error page, not a model


def fetch(name: str, url: str, digest) -> bool:
    dst = os.path.join(vision.MODEL_DIR, name)
    min_bytes = MIN_BYTES if name.endswith(".onnx") else 1
    if os.path.exists(dst):
        if os.path.getsize(dst) >= min_bytes and (not digest or sha256(dst) == digest):
            return True
        os.remove(dst)  # broken or outdated copy
    print(f"downloading {name} ...", flush=True)
    part = dst + ".part"
    try:
        urllib.request.urlretrieve(url, part)
        if os.path.getsize(part) < min_bytes:
            raise ValueError(f"download too small ({os.path.getsize(part)} bytes) - file rejected")
        if digest and sha256(part) != digest:
            raise ValueError("checksum mismatch - file rejected")
        os.replace(part, dst)
        print(f"  ok ({os.path.getsize(dst) // 1_000_000} MB)")
        return True
    except Exception as e:
        print(f"  skipped: {e}")
        if os.path.exists(part):
            os.remove(part)
        return False


def main():
    os.makedirs(vision.MODEL_DIR, exist_ok=True)
    got = {name: fetch(name, url, digest) for name, (url, digest) in FILES.items()}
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
