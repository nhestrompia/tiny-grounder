"""Apple Vision OCR over an image file (dataset building only; needs pyobjc-framework-Vision).

Returns lines as {"text", "box": [x, y, w, h], "words": [{"text", "box"}]} in image pixels, origin top-left. This reads a file on disk; it never
captures or drives the screen.
"""

from __future__ import annotations


def ocr_lines(path: str) -> list[dict]:
    import Quartz  # type: ignore[import-not-found]
    import Vision  # type: ignore[import-not-found]
    from Foundation import NSURL  # type: ignore[import-not-found]

    url = NSURL.fileURLWithPath_(path)
    source = Quartz.CGImageSourceCreateWithURL(url, None)
    image = Quartz.CGImageSourceCreateImageAtIndex(source, 0, None)
    width, height = Quartz.CGImageGetWidth(image), Quartz.CGImageGetHeight(image)
    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setUsesLanguageCorrection_(False)
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(image, None)
    ok, _err = handler.performRequests_error_([request], None)
    if not ok:
        return []
    def to_px(bb) -> list[float]:  # normalised, origin bottom-left -> pixels, origin top-left
        x, y = bb.origin.x * width, (1.0 - bb.origin.y - bb.size.height) * height
        return [x, y, bb.size.width * width, bb.size.height * height]

    lines = []
    for obs in request.results() or []:
        cand = obs.topCandidates_(1)
        if not cand:
            continue
        text = str(cand[0].string())
        words, pos = [], 0
        for word in text.split(" "):
            if word:
                box, _err = cand[0].boundingBoxForRange_error_((pos, len(word)), None)
                if box is not None:
                    words.append({"text": word, "box": [round(v, 1) for v in to_px(box.boundingBox())]})
            pos += len(word) + 1
        lines.append({"text": text, "box": [round(v, 1) for v in to_px(obs.boundingBox())], "words": words})
    return lines
