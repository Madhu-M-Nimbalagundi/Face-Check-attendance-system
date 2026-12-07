"""Face detection and encrypted LBPH-template matching."""

from __future__ import annotations

import base64
import binascii
from pathlib import Path

import cv2
import numpy as np

from . import database
from . import crypto


class RecognitionError(ValueError):
    """An image could not be used for face enrollment or recognition."""


def decode_image(data_url: str) -> np.ndarray:
    encoded = data_url.split(",", 1)[-1]
    if len(encoded) > 7_000_000:
        raise RecognitionError("Image must be under 5 MB.")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise RecognitionError("Image data is not valid base64.") from exc
    if not raw or len(raw) > 5_000_000:
        raise RecognitionError("Image must be under 5 MB.")
    image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise RecognitionError("Image could not be decoded.")
    return image


def crop_faces(image: np.ndarray) -> list[np.ndarray]:
    if image.ndim != 3 or image.shape[0] < 240 or image.shape[1] < 320:
        raise RecognitionError("Capture must be at least 320×240 pixels.")
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    cascade_path = str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml")
    detector = cv2.CascadeClassifier(cascade_path)
    found = detector.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(80, 80))
    crops = []
    for x, y, width, height in found:
        face = gray[y : y + height, x : x + width]
        if float(face.mean()) < 25 or float(face.mean()) > 230:
            raise RecognitionError("Face lighting is too dark or too bright. Adjust the light and try again.")
        if float(cv2.Laplacian(face, cv2.CV_64F).var()) < 12:
            raise RecognitionError("Face capture is too blurry. Hold the camera steady and try again.")
        crops.append(cv2.resize(face, (160, 160), interpolation=cv2.INTER_AREA))
    return crops


def template_from_face(face: np.ndarray) -> bytes:
    model = cv2.face.LBPHFaceRecognizer_create()
    model.train([face], np.asarray([1], dtype=np.int32))
    histogram = model.getHistograms()[0].astype(np.float32).reshape(-1)
    return b"LBPHT1" + histogram.tobytes()


def face_from_template(blob: bytes) -> np.ndarray:
    if not blob.startswith(b"LBPHT1"):
        raise RecognitionError("Stored face template has an unsupported format.")
    vector = np.frombuffer(blob[6:], dtype=np.float32)
    expected = 8 * 8 * 256
    if vector.size != expected:
        raise RecognitionError("Stored face template is incomplete.")
    return vector


class FaceMatcher:
    """In-memory matcher over encrypted, persisted LBPH histograms."""

    MAX_DISTANCE = 65.0

    def __init__(self) -> None:
        self.templates: dict[int, np.ndarray] = {}
        self.ready = False

    def rebuild(self) -> int:
        self.templates.clear()
        active_date=database.now_kolkata().date().isoformat()
        with database.connection() as db:
            people = [dict(row) for row in db.execute("SELECT student_id,encrypted_image FROM face_profiles WHERE delete_after IS NULL OR delete_after>=?",(active_date,)).fetchall()]
        for person in people:
            try:
                raw = crypto.decrypt_data(person["encrypted_image"])
            except RuntimeError:
                continue
            try:
                if raw.startswith(b"LBPHT1"):
                    vector=face_from_template(raw)
                else:
                    # Upgrade legacy encrypted photographs in place after a successful decrypt.
                    image=cv2.imdecode(np.frombuffer(raw,dtype=np.uint8),cv2.IMREAD_COLOR)
                    if image is None: continue
                    detected=crop_faces(image)
                    if len(detected)!=1: continue
                    template=template_from_face(detected[0])
                    vector=face_from_template(template)
                    with database.connection() as db:
                        db.execute("UPDATE face_profiles SET encrypted_image=? WHERE student_id=?",(crypto.encrypt_data(template),person["student_id"]))
                self.templates[person["student_id"]]=vector
            except (RecognitionError, RuntimeError, cv2.error):
                continue
        self.ready = bool(self.templates)
        return len(self.templates)

    def identify(self, face: np.ndarray) -> tuple[int | None, float]:
        if not self.ready:
            return None, float("inf")
        query=face_from_template(template_from_face(face))
        ranked=[]
        for student_id, reference in self.templates.items():
            # Match OpenCV LBPH's symmetric alternative chi-square histogram metric.
            distance=float(cv2.compareHist(query.reshape(1,-1),reference.reshape(1,-1),cv2.HISTCMP_CHISQR_ALT))
            ranked.append((distance,student_id))
        distance,label=min(ranked,default=(float("inf"),None))
        if distance > self.MAX_DISTANCE or label is None:
            return None, distance
        return int(label), distance
