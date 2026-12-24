"""Local Haar detection and encrypted multi-sample LBPH matching."""
from __future__ import annotations

import base64
import binascii
import os
import threading
from pathlib import Path
import cv2
import numpy as np
from . import crypto, database

class RecognitionError(ValueError):
    """A capture could not be used safely."""

def decode_image(data_url: str) -> np.ndarray:
    encoded = data_url.split(",", 1)[-1]
    if len(encoded) > 7_000_000:
        raise RecognitionError("Image must be under 5 MB.")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise RecognitionError("Invalid image encoding.") from exc
    if not raw or len(raw) > 5_000_000:
        raise RecognitionError("Image must be under 5 MB.")
    image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise RecognitionError("Image could not be decoded.")
    return image

_local = threading.local()


def view_change(first, second):
    """Mean residual after removing uniform brightness and contrast changes."""
    a, b = first.astype(np.float32), second.astype(np.float32)
    a -= a.mean()
    b -= b.mean()
    sa, sb = float(a.std()), float(b.std())
    if min(sa, sb) < 1:
        return 0.0
    return float(np.mean(np.abs(a / sa - b / sb))) * min(sa, sb)


def crop_faces(image: np.ndarray, *, guided:bool=False, positions=None) -> list[np.ndarray]:
    if image.ndim != 3 or image.shape[0] < 240 or image.shape[1] < 320:
        raise RecognitionError("Capture must be at least 320×240 pixels.")
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    detector = getattr(_local, "cascade", None)
    if detector is None:
        detector = cv2.CascadeClassifier(str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"))
        _local.cascade = detector
    if detector.empty():
        raise RecognitionError("Face detector is unavailable.")
    found = detector.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(80,80))
    if guided and len(found)==1:
        x,y,w,h=found[0]
        if w<image.shape[1]*0.18 or h<image.shape[0]*0.22:
            raise RecognitionError("Move closer to the camera.")
        if w>image.shape[1]*0.7 or h>image.shape[0]*0.88:
            raise RecognitionError("Move slightly farther from the camera.")
        if not .25*image.shape[1]<=x+w/2<=.75*image.shape[1] or not .2*image.shape[0]<=y+h/2<=.8*image.shape[0]:
            raise RecognitionError("Keep your face inside the positioning guide.")
    crops = []
    for x,y,w,h in found:
        face = gray[y:y+h,x:x+w]
        issue=None
        if not 25 <= float(face.mean()) <= 230:
            issue="Face lighting is too dark or too bright."
        elif float(cv2.Laplacian(face, cv2.CV_64F).var()) < 12:
            issue="Face capture is too blurry."
        if positions is not None:positions.append(((x,y,w,h),issue or "Clear"))
        elif issue:raise RecognitionError(issue)
        crops.append(None if issue else cv2.resize(face, (160,160), interpolation=cv2.INTER_AREA))
    return crops

def template_from_face(face: np.ndarray) -> bytes:
    model = cv2.face.LBPHFaceRecognizer_create()
    model.train([face], np.asarray([1], dtype=np.int32))
    return b"LBPHT1" + model.getHistograms()[0].astype(np.float32).reshape(-1).tobytes()

def face_from_template(blob: bytes) -> np.ndarray:
    if not blob.startswith(b"LBPHT1"):
        raise RecognitionError("Unsupported face template.")
    vector = np.frombuffer(blob[6:], dtype=np.float32)
    if vector.size != 8*8*256:
        raise RecognitionError("Incomplete face template.")
    return vector

def template_from_faces(faces: list[np.ndarray]) -> bytes:
    return b"LBPHM1" + bytes([len(faces)]) + b"".join(template_from_face(f)[6:] for f in faces)

def vectors_from_template(blob: bytes) -> list[np.ndarray]:
    if blob.startswith(b"LBPHT1"):
        return [face_from_template(blob)]
    if not blob.startswith(b"LBPHM1") or len(blob)<7:
        raise RecognitionError("Unsupported face template.")
    count=blob[6]
    size=8*8*256*4
    if not 1<=count<=10 or len(blob)!=7+count*size:
        raise RecognitionError("Incomplete face template.")
    return [np.frombuffer(blob[7+i*size:7+(i+1)*size],dtype=np.float32) for i in range(count)]

def vectors_from_encrypted_profile(ciphertext: bytes) -> list[np.ndarray]:
    """Decode existing template formats without modifying stored biometric data."""
    raw=crypto.decrypt_data(ciphertext)
    if raw.startswith((b"LBPHT1",b"LBPHM1")):
        return vectors_from_template(raw)
    image=cv2.imdecode(np.frombuffer(raw,dtype=np.uint8),cv2.IMREAD_COLOR)
    if image is None:
        raise RecognitionError("Stored face template cannot be decoded.")
    faces=crop_faces(image)
    if len(faces)!=1:
        raise RecognitionError("Stored face profile is not usable.")
    return [face_from_template(template_from_face(faces[0]))]


def histogram_distance(query,reference):
    return float(cv2.compareHist(query.reshape(1,-1),reference.reshape(1,-1),cv2.HISTCMP_CHISQR_ALT))


def duplicate_severity(query_vectors,reference_vectors):
    """Compare all sample pairs. Avoid winner-margin assumptions during screening."""
    distances=[min(histogram_distance(q,r) for r in reference_vectors) for q in query_vectors]
    if min(distances)<=45 or sum(d<=FaceMatcher.MAX_DISTANCE for d in distances)>=2:
        return "strong"
    if min(distances)<=FaceMatcher.MAX_DISTANCE or sum(d<=FaceMatcher.MAX_DISTANCE+15 for d in distances)>=2:
        return "uncertain"
    return None


def possible_duplicate(query_vectors,reference_vectors):
    return duplicate_severity(query_vectors,reference_vectors) is not None


def consistent_samples(vectors):
    # LBPH distance is a heuristic; allow pose variation but reject very
    # dissimilar individual views. Supervised identity verification is required.
    return all(histogram_distance(vectors[i],vectors[j])<=105 for i in range(len(vectors)) for j in range(i))


def profile_version(ciphertext):
    # Version of an encrypted record, used only to bind review decisions.
    import hashlib
    return hashlib.sha256(ciphertext).hexdigest()


def review_existing_profiles(db,profiles):
    """Flag unresolved pairs; leave encrypted profiles and attendance intact."""
    blocked=set()
    ids=sorted(profiles)
    now=database.now_kolkata().isoformat(timespec="seconds")
    for i,student in enumerate(ids):
        for other in ids[i+1:]:
            first,v1=profiles[student]
            second,v2=profiles[other]
            forward=duplicate_severity(first,second)
            reverse=duplicate_severity(second,first)
            severity="strong" if "strong" in (forward,reverse) else forward or reverse
            if not severity:continue
            db.execute("""INSERT OR IGNORE INTO face_identity_reviews(student_id,other_student_id,kind,severity,state,
              profile_version,other_version,created_at) VALUES(?,?,'existing',?,'pending',?,?,?)""",
              (student,other,severity,v1,v2,now))
            row=db.execute("""SELECT state FROM face_identity_reviews WHERE student_id=? AND other_student_id=?
              AND kind='existing' AND profile_version=? AND other_version=?""",(student,other,v1,v2)).fetchone()
            if severity=="strong" and row["state"]=="distinct_verified":
                db.execute("""UPDATE face_identity_reviews SET severity='strong',state='pending',reviewed_at=NULL,reviewed_by=NULL,reason=NULL
                  WHERE student_id=? AND other_student_id=? AND kind='existing' AND profile_version=? AND other_version=?""",(student,other,v1,v2))
            if severity=="strong" or row["state"]!="distinct_verified":
                blocked.update((student,other))
    return blocked


class FaceMatcher:
    MAX_DISTANCE = float(os.environ.get("FACE_MAX_DISTANCE", "65"))
    MIN_MARGIN = float(os.environ.get("FACE_MIN_MARGIN", "8"))

    def __init__(self):
        self.templates: dict[int,list[np.ndarray]] = {}
        self.ready=False
        self.blocked=set()
        self.active_ids=None
        self.expires={}
        self.lock=threading.RLock()

    def rebuild(self) -> int:
        today=database.now_kolkata().date().isoformat()
        with self.lock:
            profiles={}
            active=set()
            expires={}
            with database.connection(immediate=True) as db:
                for person in db.execute("""SELECT fp.student_id,fp.encrypted_image,fp.delete_after,s.is_active FROM face_profiles fp JOIN students s ON s.id=fp.student_id
                    WHERE fp.delete_after IS NULL OR fp.delete_after>=?""",(today,)):
                    try:
                        raw=person["encrypted_image"]
                        profiles[person["student_id"]]=(vectors_from_encrypted_profile(raw),profile_version(raw))
                        if person["delete_after"]:
                            expires[person["student_id"]]=person["delete_after"]
                        if person["is_active"]:active.add(person["student_id"])
                    except (RecognitionError, RuntimeError, ValueError, cv2.error):
                        continue
                blocked=review_existing_profiles(db,profiles)
            self.blocked=blocked
            self.active_ids=active
            self.expires=expires
            self.templates={i:v[0] for i,v in profiles.items()}
            self.ready=bool(active-blocked)
            return len(self.templates)

    def usable_ids(self):
        with self.lock:
            today=database.now_kolkata().date().isoformat()
            active=set(self.templates) if self.active_ids is None else self.active_ids
            return {i for i in active-self.blocked if self.expires.get(i,today)>=today}

    def identify(self, face: np.ndarray, allowed_ids=None, exclude_id=None) -> tuple[int | None,float]:
        query=face_from_template(template_from_face(face)).reshape(1,-1)
        return self.identify_vector(query,allowed_ids,exclude_id)

    def identify_vector(self,query,allowed_ids=None,exclude_id=None,*,live=False):
        with self.lock:
            ranked=[]
            nearest={}
            today=database.now_kolkata().date().isoformat()
            for student_id, vectors in self.templates.items():
                if student_id==exclude_id or self.expires.get(student_id,today)<today:
                    continue
                distances=[float(cv2.compareHist(query,v.reshape(1,-1),cv2.HISTCMP_CHISQR_ALT)) for v in vectors]
                nearest[student_id]=min(distances)
                ranked.append((float(np.median(distances)),student_id))
            ranked.sort()
            if not ranked:
                return None,float("inf")
            distance,label=ranked[0]
            # A turned view can be far from both other poses even on exact
            # replay. Require a strong same-pose match AND cross-view support
            # for multi-frame review. Keep the real median for auto-credit.
            if live and any(d-nearest[label]<self.MIN_MARGIN for i,d in nearest.items() if i!=label):
                return None,distance
            pose_supported=(live and len(self.templates[label])>=3 and
                            nearest[label]<=min(40,self.MAX_DISTANCE) and
                            distance<=min(80,self.MAX_DISTANCE+15))
            if (distance>self.MAX_DISTANCE and not pose_supported) or (len(ranked)>1 and ranked[1][0]-distance<self.MIN_MARGIN):
                return None,distance
            if label in self.blocked or (self.active_ids is not None and label not in self.active_ids) or (allowed_ids is not None and label not in allowed_ids):
                return None,distance
            return label,distance
