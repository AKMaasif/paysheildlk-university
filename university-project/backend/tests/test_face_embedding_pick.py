"""Which scan frames get the slow face embedding (the speed-up for the face scan check)."""
from app import face
from app.face import Observation, pick_for_embedding


def _obs(n_faces=1):
    return Observation(faces=n_faces, width=640, height=480, box=(1, 1, 2, 2) if n_faces == 1 else None)


def test_never_more_than_the_limit(monkeypatch):
    monkeypatch.setattr(face, "_identity_grade", lambda o, need_embedding=True: True)
    monkeypatch.setattr(face, "_quality_score", lambda o: id(o) % 97)
    picked = pick_for_embedding([_obs() for _ in range(20)])
    assert len(picked) <= face.EMBED_MAX
    assert len(set(picked)) == len(picked)


def test_first_middle_and_last_face_frames_are_always_included(monkeypatch):
    monkeypatch.setattr(face, "_identity_grade", lambda o, need_embedding=True: False)  # nothing is a good frontal frame
    frames = [_obs(0), _obs(), _obs(), _obs(2), _obs(), _obs(), _obs(0)]
    picked = pick_for_embedding(frames)
    seen = [1, 2, 4, 5]
    assert set(picked) == {seen[0], seen[len(seen) // 2], seen[-1]}
    assert 0 not in picked and 3 not in picked and 6 not in picked  # no face, or two faces: never embedded


def test_best_quality_frames_come_first(monkeypatch):
    monkeypatch.setattr(face, "_identity_grade", lambda o, need_embedding=True: True)
    frames = [_obs() for _ in range(10)]
    scores = {id(o): i for i, o in enumerate(frames)}
    monkeypatch.setattr(face, "_quality_score", lambda o: scores[id(o)])
    picked = pick_for_embedding(frames)
    assert {9, 8, 7, 6, 5} <= set(picked)


def test_no_face_means_nothing_to_embed():
    assert pick_for_embedding([_obs(0), _obs(0)]) == []
    assert pick_for_embedding([]) == []
