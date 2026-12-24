"""Spatial, short-lived tracks. Never persist frames or use motion as proof of identity."""
from collections import Counter, deque
from statistics import median
from .recognition import view_change


def overlap(a,b):
    x,y,w,h=a
    i,j,u,v=b
    area=max(0,min(x+w,i+u)-max(x,i))*max(0,min(y+h,j+v)-max(y,j))
    return area/max(1,w*h+u*v-area)


class Track:
    def __init__(self,box):
        self.box=box
        self.gap=0
        self.votes=deque(maxlen=6)
        self.previous=None
        self.confirmed=None
        self.unknown=0

    def update(self,person,distance,face):
        self.gap=0
        if person is None:
            self.unknown+=1
            self.votes.append((None,None,False))
            # Brief distance spikes after a match are uncertainty, never new identity evidence.
            # Sustained rejection still raises an exception for a possible different person.
            if self.unknown >= (12 if self.confirmed is not None else 5):
                self.confirmed=self.previous=None
                self.votes.clear()
                return "Unknown or uncertain", "unknown_or_uncertain", None
            return "Checking identity",None,None
        self.unknown=0
        if self.confirmed not in (None,person) or any(i not in (None,person) for i,_,_ in self.votes):
            self.votes.clear()
            self.previous=self.confirmed=None
            return "Identity changed - review","ambiguous",None
        moved=self.previous is not None and view_change(face,self.previous)>=1.5
        self.previous=face.copy()
        self.votes.append((person,distance,moved))
        valid=[d for i,d,_ in self.votes if i==person]
        if len(valid)>=4 and sum(m for _,_,m in self.votes)>=2:
            self.confirmed=person
            return "Confirmed","candidate",float(median(valid))
        return f"Recognising {min(4,len(valid))}/4 - natural movement needed",None,None


class Tracking:
    def __init__(self):
        self.tracks=[]
        self.sent=set()

    def process(self,observations):
        # Reject associations at crossings instead of transferring a track.
        matches=[[t for t in self.tracks if overlap(box,t.box)>=.25] for box,*_ in observations]
        uses=Counter(t for options in matches for t in options)
        counts=Counter(i for _,face,i,_,_ in observations if face is not None and i is not None)
        for t in self.tracks:t.gap+=1
        events=[]
        boxes=[]
        for (box,face,person,distance,quality),options in zip(observations,matches):
            if len(options)>1 or any(uses[t]>1 for t in options) or counts[person]>1:
                for t in options:t.gap=10
                label,outcome,score="Ambiguous - review","ambiguous",None
            elif face is None:
                label,outcome,score=quality,None,None
            else:
                if options and options[0].gap==1:
                    t=options[0]
                else:
                    if options:options[0].gap=10
                    t=Track(box)
                    self.tracks.append(t)
                t.box=box
                label,outcome,score=t.update(person,distance,face)
            confirmed=person if outcome=="candidate" else None
            boxes.append(dict(box=list(map(int,box)),status=label,student=confirmed,quality=quality,distance=score))
            key=(outcome,confirmed)
            if outcome and key not in self.sent:
                events.append((outcome,confirmed,score))
                self.sent.add(key)
        self.tracks=[t for t in self.tracks if t.gap<=(4 if t.confirmed is not None else 2)]
        return events,boxes
