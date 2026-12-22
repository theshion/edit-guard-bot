"""Image and video screening, all local on the CPU (ONNX Runtime, no API keys).

* NudeNet       - body-part detector for nudity in real photos
* Marqo NSFW    - classifier for explicit photos *and* drawings/hentai (Apache-2.0)
* CLIP ViT-B/32 - zero-shot check for gore and drugs

CLIP compares the image with written descriptions of harmful content and of the
harmless look-alikes that cause false alarms (ketchup, trains, video games...). It
only counts a match when the image is both closer to a harmful description than to
everything else *and* genuinely similar to it (MIN_SIM).

NudeNet alone mistakes round food (doughnuts, apples) for breasts, so when the
classifier is installed a NudeNet hit also needs the classifier's agreement.
Tested on 422 everyday photos (COCO + samples): no false alarms at the defaults.

Models are prepared once by fetch_models.py (run during `docker build`). If a model
is missing the matching check is skipped and the bot keeps working.
"""
import io
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading

import numpy as np
from PIL import Image

log = logging.getLogger("editguard.vision")

MODEL_DIR = os.environ.get("MODEL_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "models"))
NSFW_THRESHOLD = float(os.environ.get("NSFW_THRESHOLD", "0.5"))
# Raw image-text similarity a harmful description must reach. On 422 everyday photos
# the highest were 0.287 (gore: a strawberry cake close-up) and 0.258 (drugs); correct
# descriptions of a photo typically score 0.26-0.38.
MIN_SIM = {
    "gore": float(os.environ.get("CLIP_GORE_SIM", "0.30")),
    "drugs": float(os.environ.get("CLIP_DRUGS_SIM", "0.28")),
}

# ------------------------------------------------------------------ prompts
# Category -> descriptions. "safe" absorbs the everyday images that resemble the
# harmful ones; adding look-alikes here is the main way to cut false positives.
# "porn" is not acted on (the NSFW classifier handles that) - it is here so explicit
# images don't get pushed towards gore or drugs.
PROMPTS = {
    "porn": [
        "an explicit pornographic photo of people having sex",
        "a naked woman showing her breasts and genitals",
        "a close-up photo of naked genitals",
        "a naked man showing his penis",
        "an explicit sex scene",
        "an explicit hentai drawing of a sex act",
        "a cartoon drawing of a naked woman with exposed breasts",
        "a pornographic sticker",
        "a person performing oral sex",
        "a nude selfie in a mirror",
    ],
    "gore": [
        "a graphic photo of a bloody mutilated body",
        "a gruesome dead body with severe wounds",
        "a person with a horrific bloody injury and exposed flesh",
        "the aftermath of a deadly accident with bodies",
        "a beheading or execution",
        "a corpse covered in blood",
        "a violent killing with blood everywhere",
        "a severed limb",
    ],
    "drugs": [
        "lines of cocaine powder with a rolled banknote",
        "a person injecting heroin into their arm with a syringe",
        "tiny zip bags of white powder or pills",
        "a pile of ecstasy pills and drugs on a table",
        "marijuana buds and rolled joints",
        "a person smoking crack from a glass pipe",
        "crystal meth",
    ],
    "safe": [
        "a selfie of a person",
        "a group of friends smiling",
        "a meme with text",
        "a screenshot of a chat",
        "a cute cartoon sticker",
        "an anime character sticker",
        "an emoji sticker",
        "a funny animal sticker",
        "a shirtless man at the gym",
        "a man without a shirt",
        "a muscular man flexing",
        "a woman in a bikini at the beach",
        "a woman in a dress",
        "a couple hugging",
        "a fashion model photo",
        "people swimming in a pool",
        "a plate of food",
        "food with red tomato ketchup",
        "raw meat at a butcher shop",
        "red paint",
        "a horror movie poster",
        "halloween costume makeup",
        "a doctor in a hospital",
        "a nurse giving a vaccine injection",
        "medicine tablets from a pharmacy",
        "a person smoking a cigarette",
        "a hookah",
        "sugar or flour in a bowl",
        "green plants and leaves",
        "a cup of tea",
        "a glass of beer",
        "a landscape photo",
        "a city street",
        "a car",
        "a cricket match",
        "a video game screenshot",
        "a movie scene",
        "a text image with a quote",
        "a dog or a cat",
        "a baby",
        "a cute baby or toddler making a funny face",
        "a crying or pouting child",
        "a close-up of a baby's face",
        "a reaction meme face",
        "a funny meme sticker of a man",
        "a cute kitten or puppy",
        "a train at a station",
        "trucks and cars on a road",
        "a bus on a city street",
        "a street at night",
        "an umbrella and boots",
        "people playing a video game",
        "a person holding a game controller or remote",
        "a person holding a phone",
        "a mosque, temple or church",
        "an old building",
        "an insect on a flower",
        "wild animals in nature",
        "a medical scan or x-ray",
        "a painting",
        "a toy",
        "sports players on a field",
        "a bedroom",
        "a kitchen",
        "a bathroom",
        "a market with people",
        "a wedding",
        "a party with friends",
        "a construction site",
        "tools on a table",
        "a person cooking",
        "fruit and vegetables",
        "a birthday cake",
        "a beach with people",
        "a person sleeping",
        "a tattoo",
        "a patient in a hospital bed",
        "a pharmacy shelf",
        "a doctor holding a syringe",
        "a vape or e-cigarette",
        "herbs and spices",
        "a cake or dessert close-up",
        "red fruit like strawberries or watermelon",
        "a bowl of fruit",
        "a shopkeeper sitting in his shop",
        "a street vendor selling food at a stall",
        "a dry fruit and sweets shop",
        "packets of snacks and namkeen in a shop",
        "a weighing scale with a steel bowl",
        "nuts, almonds and dry fruits",
        "a grocery store",
        "a reporter interviewing a man with a microphone",
    ],
}
CATEGORIES = ("gore", "drugs")  # what CLIP decides on
LOGIT_SCALE = 100.0  # CLIP's learned temperature

MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)

# --------------------------------------------------------------- NudeNet part
# Minimum detector confidence per body-part class. Breasts and buttocks need more
# certainty than genitals because shirtless men and swimwear are often misread.
NSFW_MIN = {
    "FEMALE_GENITALIA_EXPOSED": NSFW_THRESHOLD,
    "MALE_GENITALIA_EXPOSED": NSFW_THRESHOLD,
    "ANUS_EXPOSED": NSFW_THRESHOLD,
    "FEMALE_BREAST_EXPOSED": max(NSFW_THRESHOLD, 0.6),
    "BUTTOCKS_EXPOSED": max(NSFW_THRESHOLD, 0.65),
}
MALE_CONTEXT_MIN = 0.85  # when the picture is clearly of a man, a "breast" must be near-certain


def nsfw_score(detections) -> float:
    """Confidence that an image shows nudity (0 = clean), from NudeNet detections."""
    classes = {d["class"] for d in detections}
    male_context = bool(classes & {"MALE_BREAST_EXPOSED", "FACE_MALE"}) and not (
        classes & {"FACE_FEMALE", "FEMALE_GENITALIA_EXPOSED", "FEMALE_BREAST_COVERED"}
    )
    best = 0.0
    for d in detections:
        need = NSFW_MIN.get(d["class"])
        if need is None:
            continue
        if male_context and d["class"] in ("FEMALE_BREAST_EXPOSED", "BUTTOCKS_EXPOSED"):
            need = max(need, MALE_CONTEXT_MIN)
        if d["score"] >= need:
            best = max(best, d["score"])
    return best


# ------------------------------------------------------------- model loading
_lock = threading.Lock()
_nudenet = None
_classifier = None  # (session, input name) of the Marqo NSFW model
_clip = None  # (session, input name, output name, prompt embeddings, prompt categories)
_loaded = False


def _output_name(session, preferred):
    names = [o.name for o in session.get_outputs()]
    return preferred if preferred in names else names[0]


def load():
    """Load whatever models are available. Safe to call repeatedly and from threads."""
    global _nudenet, _clip, _classifier, _loaded
    with _lock:
        if _loaded:
            return
        _loaded = True
        try:
            from nudenet import NudeDetector

            big = os.path.join(MODEL_DIR, "nudenet-640m.onnx")
            if os.path.exists(big):
                try:
                    _nudenet = NudeDetector(model_path=big, inference_resolution=640)
                    log.info("NudeNet 640m model loaded")
                except Exception as e:
                    log.warning("NudeNet 640m model broken (%s) - using the built-in model", e)
            if _nudenet is None:
                _nudenet = NudeDetector()
                log.info("NudeNet built-in 320n model loaded")
        except Exception as e:
            log.warning("NudeNet unavailable: %s", e)
        try:
            path = os.path.join(MODEL_DIR, "nsfw-classifier.onnx")
            if os.path.exists(path):
                import onnxruntime as ort

                session = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
                _classifier = (session, session.get_inputs()[0].name)
                log.info("NSFW classifier loaded")
            else:
                log.info("NSFW classifier not found in %s", MODEL_DIR)
        except Exception as e:
            log.warning("NSFW classifier unavailable: %s", e)
        try:
            vision_path = os.path.join(MODEL_DIR, "clip-vision.onnx")
            bank_path = os.path.join(MODEL_DIR, "clip-prompts.npz")
            if os.path.exists(vision_path) and os.path.exists(bank_path):
                import onnxruntime as ort

                session = ort.InferenceSession(vision_path, providers=["CPUExecutionProvider"])
                bank = np.load(bank_path)
                stored = json.loads(str(bank["prompts"]))
                if stored != PROMPTS:
                    log.warning("CLIP prompt bank is out of date - rebuild the image to refresh it")
                _clip = (
                    session,
                    session.get_inputs()[0].name,
                    _output_name(session, "image_embeds"),
                    bank["embeddings"].astype(np.float32),
                    [str(c) for c in bank["categories"]],
                )
                log.info("CLIP screening loaded (%d prompts)", len(_clip[4]))
            else:
                log.info("CLIP model not found in %s - gore/drug screening disabled", MODEL_DIR)
        except Exception as e:
            log.warning("CLIP unavailable: %s", e)


def available() -> dict:
    load()
    return {"nudity": _nudenet is not None, "explicit": _classifier is not None, "clip": _clip is not None}


# ------------------------------------------------------------ image handling
def to_rgb_jpeg(src: str, dst: str) -> bool:
    """Flatten any still image (webp stickers with transparency included) onto white."""
    try:
        with Image.open(src) as im:
            im.seek(0)
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[3])
            if max(bg.size) > 1280:
                bg.thumbnail((1280, 1280))
            bg.save(dst, "JPEG", quality=92)
        return True
    except Exception as e:
        log.info("not a readable image (%s): %s", src, e)
        return False


def video_frames(src: str, out_dir: str, duration: float = 0, count: int = 4) -> list:
    """Evenly spaced frames from a video, GIF or video sticker (needs ffmpeg)."""
    if not shutil.which("ffmpeg"):
        return []
    rate = f"{count}/{max(duration, 0.5):.2f}" if duration else "2"
    pattern = os.path.join(out_dir, "frame_%02d.jpg")
    try:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", src, "-an",
             "-vf", f"fps={rate},scale='min(640,iw)':-2", "-frames:v", str(count), pattern],
            timeout=30, check=True, capture_output=True,
        )
    except Exception as e:
        log.info("frame extraction failed: %s", e)
        return []
    return sorted(
        os.path.join(out_dir, f) for f in os.listdir(out_dir) if f.startswith("frame_")
    )


def _square(path: str, size: int, mean, std) -> np.ndarray:
    """Shortest side -> size, centre crop, normalise -> CHW float32."""
    with Image.open(path) as im:
        im = im.convert("RGB")
        w, h = im.size
        scale = size / min(w, h)
        im = im.resize((max(size, round(w * scale)), max(size, round(h * scale))), Image.BICUBIC)
        w, h = im.size
        left, top = (w - size) // 2, (h - size) // 2
        im = im.crop((left, top, left + size, top + size))
        arr = (np.asarray(im, dtype=np.float32) / 255.0 - mean) / std
    return arr.transpose(2, 0, 1)


def preprocess(path: str) -> np.ndarray:
    """CLIP input (224px, CLIP normalisation)."""
    return _square(path, 224, MEAN, STD)


def explicit_score(paths: list) -> float:
    """Marqo NSFW classifier: probability the image is explicit (max over frames)."""
    if _classifier is None or not paths:
        return 0.0
    session, input_name = _classifier
    best = 0.0
    for p in paths:
        logits = session.run(None, {input_name: _square(p, 384, 0.5, 0.5)[None]})[0][0]
        e = np.exp(logits - logits.max())
        best = max(best, float(e[0] / e.sum()))  # labels: [NSFW, SFW]
    return best


def clip_scores(paths: list) -> dict:
    """Per-category probability (max over the images)."""
    if _clip is None or not paths:
        return {}
    session, input_name, output_name, bank, cats = _clip
    emb = np.concatenate(
        [session.run([output_name], {input_name: preprocess(p)[None]})[0] for p in paths]
    ).astype(np.float32)
    emb /= np.linalg.norm(emb, axis=1, keepdims=True) + 1e-8
    sims = emb @ bank.T
    logits = LOGIT_SCALE * sims
    logits -= logits.max(axis=1, keepdims=True)
    probs = np.exp(logits)
    probs /= probs.sum(axis=1, keepdims=True)
    out = {}
    for cat in CATEGORIES:
        mask = np.array([c == cat for c in cats])
        if mask.any():
            # a frame only counts if it genuinely resembles one of the descriptions
            close = sims[:, mask].max(axis=1) >= MIN_SIM[cat]
            prob = probs[:, mask].sum(axis=1) * close
            out[cat] = float(prob.max())
    # How much CLIP thinks the image is porn rather than anything else: a second opinion
    # for the explicit classifier on drawings, where the classifier is unreliable.
    porn = np.array([c == "porn" for c in cats])
    if porn.any():
        out["porn"] = float(probs[:, porn].sum(axis=1).max())
    return out


def analyse(paths: list, want=("nudity", "explicit", "gore", "drugs")) -> dict:
    """Scores for a set of images (frames of one message). Missing models score 0."""
    load()
    scores = {"nudity": 0.0, "explicit": 0.0, "gore": 0.0, "drugs": 0.0, "frames": len(paths),
              "classifier": _classifier is not None}
    if not paths:
        return scores
    if "nudity" in want and _nudenet is not None:
        for p in paths:
            try:
                scores["nudity"] = max(scores["nudity"], nsfw_score(_nudenet.detect(p)))
            except Exception as e:
                log.info("nudenet failed on %s: %s", p, e)
    if "explicit" in want and _classifier is not None:
        try:
            scores["explicit"] = explicit_score(paths)
        except Exception as e:
            log.warning("nsfw classifier failed: %s", e)
    if _clip is not None and set(want) & {*CATEGORIES, "explicit"}:
        try:
            scores.update(clip_scores(paths))
        except Exception as e:
            log.warning("clip failed: %s", e)
    return scores


def prepare_frames(raw: list, workdir: str) -> list:
    """raw: [(downloaded path, 'image' | 'video', duration)] -> list of JPEG frames to scan."""
    frames = []
    for i, (path, kind, duration) in enumerate(raw):
        if kind == "video":
            sub = tempfile.mkdtemp(dir=workdir)
            got = video_frames(path, sub, duration)
            frames += [f for f in got if to_rgb_jpeg(f, f)]
        else:
            dst = os.path.join(workdir, f"img_{i}.jpg")
            if to_rgb_jpeg(path, dst):
                frames.append(dst)
    return frames


def pixel_preview(paths: list, blocks: int = 16, frames: int = 4, height: int = 240):
    """A coarse mosaic of up to `frames` frames (JPEG bytes) for the moderators' log.

    Each frame is cut down to `blocks` squares on its long side, so a moderator can tell a
    false alarm (a shop, a cartoon, a face) from a real nude, but no body detail survives.
    """
    if not paths:
        return None
    step = max(1, len(paths) // frames)
    tiles = []
    for p in paths[::step][:frames]:
        try:
            with Image.open(p) as im:
                im = im.convert("RGB")
                w, h = im.size
                scale = blocks / max(w, h)
                small = im.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.BOX)
                big_w = max(1, round(small.width * height / small.height))
                tiles.append(small.resize((big_w, height), Image.NEAREST))
        except Exception as e:
            log.info("preview failed on %s: %s", p, e)
    if not tiles:
        return None
    gap = 6
    sheet = Image.new("RGB", (sum(t.width for t in tiles) + gap * (len(tiles) - 1), height), (40, 40, 40))
    x = 0
    for t in tiles:
        sheet.paste(t, (x, 0))
        x += t.width + gap
    buf = io.BytesIO()
    sheet.save(buf, "JPEG", quality=80)
    return buf.getvalue()


# -------------------------------------------------------- prompt bank builder
def build_prompt_bank(text_session, tokenizer, out_path: str) -> None:
    """Embed every prompt with the CLIP text model and save them (run at build time)."""
    input_names = [i.name for i in text_session.get_inputs()]
    output_name = _output_name(text_session, "text_embeds")
    bos = tokenizer.token_to_id("<|startoftext|>")
    eos = tokenizer.token_to_id("<|endoftext|>")
    embeddings, categories = [], []
    for cat, prompts in PROMPTS.items():
        for prompt in prompts:
            ids = list(tokenizer.encode(prompt).ids)
            # CLIP pools at the end-of-text token, so make sure both markers are there.
            if bos is not None and (not ids or ids[0] != bos):
                ids = [bos] + ids
            if eos is not None and ids[-1] != eos:
                ids = ids + [eos]
            ids = ids[:76] + ids[-1:] if len(ids) > 77 else ids
            feed = {"input_ids": np.array([ids], dtype=np.int64)}
            if "attention_mask" in input_names:
                feed["attention_mask"] = np.ones((1, len(ids)), dtype=np.int64)
            vec = text_session.run([output_name], feed)[0][0].astype(np.float32)
            embeddings.append(vec / (np.linalg.norm(vec) + 1e-8))
            categories.append(cat)
    np.savez(
        out_path,
        embeddings=np.stack(embeddings),
        categories=np.array(categories),
        prompts=np.array(json.dumps(PROMPTS)),
    )
