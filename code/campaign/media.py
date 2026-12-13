"""Decode original presentation timestamps and bound the visual payload."""
import base64
import hashlib
import io
import asyncio
import shutil
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from PIL import Image, ImageOps


def encode(im):
    out = io.BytesIO()
    im.save(out, "PNG")
    return base64.b64encode(out.getvalue()).decode("ascii")


def frames(path, windows, step=750):
    """Use actual PTS in half-open windows. Sample edges and interior separately."""
    import av
    if step <= 0:
        raise ValueError("Invalid sampling interval")
    with av.open(str(path)) as video:
        stream = video.streams.video[0]
        start = stream.start_time or 0
        if not windows:
            duration = int((stream.duration or 0)*stream.time_base*1000)
            if duration <= 0:
                raise ValueError("No playback duration")
            windows = [(0, duration, None)]
            step = max(step, duration//12)
        for lo, hi, sid in windows:
            if not 0 <= lo < hi:
                raise ValueError("Invalid window")
            video.seek(start+int(Fraction(lo, 1000)/stream.time_base), stream=stream)
            chosen, last, target = [], None, lo
            for frame_no,frame in enumerate(video.decode(stream)):
                if frame_no>=18000 or len(chosen)>=128:
                    raise ValueError("Playback inspection bound exceeded")
                if frame.pts is None:
                    continue
                t = (frame.pts-start)*stream.time_base*1000
                if t >= hi:
                    break
                if t < lo:
                    continue
                last = (t, frame)
                if t >= target:
                    chosen.append(last)
                    target += step
            if not chosen:
                raise ValueError("No frame in requested playback window")
            if last[0] != chosen[-1][0]:
                chosen.append(last)
            for ts, frame in chosen:
                yield frame.to_image(), dict(ms=int(ts), start_ms=lo, end_ms=hi, segment=sid)


def decode(root, ad, segments, step=750, crop_pct=100):
    if not 0 < crop_pct <= 100:
        raise ValueError("Invalid crop")
    for card, rel in enumerate(ad["media_path"].splitlines(), 1):
        path = (root/rel).resolve()
        if not path.is_relative_to((root/"media").resolve()):
            raise ValueError("Media path escaped dataset")
        with path.open("rb") as source:
            digest = hashlib.file_digest(source,"sha256").hexdigest()
        windows = sorted((s["segment_start_ms"], s["segment_end_ms"], s["segment_report_id"])
                         for s in segments)
        if path.suffix.lower() == ".mp4":
            images = frames(path, windows, step)
        else:
            with Image.open(path) as src:
                images = [(ImageOps.exif_transpose(src).convert("RGB"), {})]
        for im, position in images:
            if crop_pct < 100:
                im = im.crop((0, 0, im.width, int(im.height*crop_pct/100)))
            data = encode(im)
            yield dict(card=card, path=rel, sha256=digest, crop_pct=crop_pct,
                       frame_sha256=hashlib.sha256(data.encode()).hexdigest(), **position), data


def ocr(batch):
    """Unavailable OCR is explicit. Preserve each image's identity."""
    if not batch:
        return []
    if sys.platform == "win32":
        try:
            from winrt.windows.media.ocr import OcrEngine
            from winrt.windows.graphics.imaging import BitmapDecoder
            from winrt.windows.storage.streams import InMemoryRandomAccessStream, DataWriter
        except ImportError:
            pass
        else:
            async def recognize():
                result = []
                engine = OcrEngine.try_create_from_user_profile_languages()
                if engine is None:
                    return [None]*len(batch)
                for data in batch:
                    stream = InMemoryRandomAccessStream()
                    writer = DataWriter(stream)
                    writer.write_bytes(base64.b64decode(data))
                    await writer.store_async()
                    writer.detach_stream()
                    stream.seek(0)
                    decoder = await BitmapDecoder.create_async(stream)
                    bitmap = await decoder.get_software_bitmap_async()
                    result.append((await engine.recognize_async(bitmap)).text)
                    bitmap.close()
                    stream.close()
                return result
            return asyncio.run(recognize())
    if shutil.which("tesseract"):
        return [subprocess.run(["tesseract", "stdin", "stdout"], input=base64.b64decode(data),
                               capture_output=True, timeout=30, check=True).stdout.decode().strip()
                for data in batch]
    return [None]*len(batch)
