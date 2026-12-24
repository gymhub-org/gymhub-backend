import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx
from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import auth, catalog, database, models, schemas
from ..locale import request_locale

logger = logging.getLogger(__name__)


def deprecated_catalog_write(request: Request, response: Response) -> None:
    """Dependency of the manual catalog writes the library replaces (catalog spec, phase 5).

    The endpoint still works. It answers ``Deprecation: true`` and logs each call so the owner can see
    whether any client still uses it before it is removed (one release after the UI stops using it).
    """
    response.headers["Deprecation"] = "true"
    logger.warning("deprecated catalog endpoint called: %s %s", request.method, request.url.path)


DEPRECATED_WRITE = {"deprecated": True, "dependencies": [Depends(deprecated_catalog_write)]}


# Do not look up missing media again before this much time has passed.
MEDIA_RETRY_WINDOW = timedelta(days=14)


def _utcnow() -> datetime:
    """Naive UTC now; a seam so tests can inject the clock."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def _fetch_youtube_videos(name: str, muscle: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    key = os.getenv("YOUTUBE_API_KEY")
    if not key:
        return None, None
    base = "https://www.youtube.com/watch?v="
    queries = [
        f"{name} {muscle} ejercicio tutorial" if muscle else f"{name} ejercicio tutorial",
        f"{name} exercise gym" if muscle else f"{name} gym workout",
        f"{muscle} ejercicio" if muscle else f"{name} workout",
    ]
    ids: List[str] = []
    for query in queries:
        if len(ids) >= 2:
            break
        try:
            async with httpx.AsyncClient(timeout=8) as client:
                r = await client.get(
                    "https://www.googleapis.com/youtube/v3/search",
                    params={"part": "snippet", "q": query, "maxResults": 5, "type": "video", "key": key},
                )
            for item in r.json().get("items", []):
                vid = item.get("id", {}).get("videoId")
                if vid and vid not in ids:
                    ids.append(vid)
                if len(ids) >= 2:
                    break
        except Exception as e:
            logger.warning("YouTube fetch failed for '%s': %s", query, e)
    return (base + ids[0] if ids else None, base + ids[1] if len(ids) > 1 else None)


async def _fetch_pexels_image(name: str, muscle: Optional[str] = None) -> Optional[str]:
    key = os.getenv("PEXELS_API_KEY")
    if not key:
        return None
    queries = [
        f"gym fitness ejercicio {name} {muscle}" if muscle else f"gym fitness ejercicio {name}",
        f"gym fitness {muscle} exercise" if muscle else "gym fitness exercise",
    ]
    for query in queries:
        if not query:
            continue
        try:
            async with httpx.AsyncClient(timeout=8) as client:
                r = await client.get(
                    "https://api.pexels.com/v1/search",
                    params={"query": query, "per_page": 1, "orientation": "landscape"},
                    headers={"Authorization": key},
                )
            data = r.json()
            if r.status_code != 200:
                logger.warning("Pexels API error %d: %s", r.status_code, data)
                continue
            photos = data.get("photos", [])
            logger.info("Pexels query=%r → %d results", query, len(photos))
            if photos:
                return photos[0]["src"]["medium"]
        except Exception as e:
            logger.warning("Pexels fetch failed for '%s': %s", query, e)
    return None

# FastAPI router for exercise-related endpoints
router = APIRouter(tags=["exercises"])

# Predefined list of valid muscle groups
VALID_MUSCLES = [
    "pecho", "hombro", "triceps", "biceps", "espalda",
    "abdomen", "gluteos", "femoral", "cuadriceps", "gemelos"
]

def _migrate_abdomen(db: Session) -> None:
    """Merge legacy 'abdominales' muscle group into 'abdomen'."""
    abdominales = db.query(models.Muscle).filter(models.Muscle.name == "abdominales").first()
    if not abdominales:
        return
    abdomen = db.query(models.Muscle).filter(models.Muscle.name == "abdomen").first()
    if abdomen:
        db.query(models.Exercise).filter(
            models.Exercise.muscle_id == abdominales.id
        ).update({"muscle_id": abdomen.id}, synchronize_session=False)
        db.delete(abdominales)
    else:
        abdominales.name = "abdomen"
    db.commit()


def seed_muscles(db: Session) -> None:
    """Idempotently merge legacy muscles and create the missing default ones.

    Runs once at application startup, never inside a request.
    """
    _migrate_abdomen(db)
    existing = {name for (name,) in db.query(models.Muscle.name).all()}
    for m_name in VALID_MUSCLES:
        if m_name not in existing:
            db.add(models.Muscle(name=m_name))
    db.commit()


def _exercise_entries(
    db: Session, exercises: List[models.Exercise], locale: str
) -> List[schemas.ExerciseEntry]:
    """Exercises with their catalog identity; ``display_name`` is in ``locale``."""
    names = catalog.display_names(db, exercises, locale)
    return [
        schemas.ExerciseEntry.model_validate(e).model_copy(update={"display_name": names[e.id]})
        for e in exercises
    ]


@router.get("/muscles", response_model=List[schemas.MuscleEntry])
async def get_muscles(
    lang: Optional[str] = None,
    accept_language: Optional[str] = Header(None),
    db: Session = Depends(database.get_db),
):
    """Retrieves a list of all available muscle groups (pure read).

    ``display_name`` is in the locale of ``?lang=``, else ``Accept-Language``, else ``en``.
    """
    muscles = db.query(models.Muscle).all()
    locale = catalog.resolve_locale(lang, None, accept_language)
    names = catalog.display_names(db, muscles, locale)
    return [
        schemas.MuscleEntry.model_validate(m).model_copy(update={"display_name": names[m.id]})
        for m in muscles
    ]


@router.post("/muscles", response_model=schemas.Muscle, **DEPRECATED_WRITE)
async def create_muscle(
    muscle: schemas.MuscleCreate,
    current_user: models.User = Depends(auth.get_current_root_user),
    db: Session = Depends(database.get_db),
):
    """Root-only: creates a new muscle group."""
    name = muscle.name.strip().lower()
    if not name:
        raise HTTPException(status_code=400, detail="Muscle name cannot be empty")
    existing = db.query(models.Muscle).filter(models.Muscle.name == name).first()
    if existing:
        raise HTTPException(status_code=400, detail="Muscle group already exists")
    db_muscle = models.Muscle(name=name)
    db.add(db_muscle)
    try:
        db.commit()
        db.refresh(db_muscle)
    except Exception:
        db.rollback()
        raise HTTPException(status_code=400, detail="Could not create muscle group")
    return db_muscle


@router.put("/muscles/{muscle_id}", response_model=schemas.Muscle, **DEPRECATED_WRITE)
async def update_muscle(
    muscle_id: str,
    data: schemas.MuscleUpdate,
    current_user: models.User = Depends(auth.get_current_root_user),
    db: Session = Depends(database.get_db),
):
    """Root-only: renames a muscle group."""
    db_muscle = db.query(models.Muscle).filter(models.Muscle.id == muscle_id).first()
    if not db_muscle:
        raise HTTPException(status_code=404, detail="Muscle not found")
    name = data.name.strip().lower()
    if not name:
        raise HTTPException(status_code=400, detail="Muscle name cannot be empty")
    duplicate = (
        db.query(models.Muscle)
        .filter(models.Muscle.name == name, models.Muscle.id != muscle_id)
        .first()
    )
    if duplicate:
        raise HTTPException(status_code=400, detail="A muscle group with that name already exists")
    db_muscle.name = name
    db.commit()
    db.refresh(db_muscle)
    return db_muscle


def _raise_if_sets_use_exercises(db: Session, exercise_ids: List[str], label: str) -> None:
    """409 when any set (of any user) references one of ``exercise_ids``.

    Deleting a catalog item cascades to every user's sets, which is silent data loss for
    users the root cannot see. ``reset-all`` is the only explicit wipe.
    """
    if not exercise_ids:
        return
    sets_count, users_count = (
        db.query(
            func.count(models.ExerciseSet.id),
            func.count(func.distinct(models.Workout.user_id)),
        )
        .join(models.Workout, models.Workout.id == models.ExerciseSet.workout_id)
        .filter(models.ExerciseSet.exercise_id.in_(exercise_ids))
        .one()
    )
    if sets_count:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{label} is in use by {sets_count} set(s) from {users_count} user(s); "
                "nothing was deleted"
            ),
        )


@router.delete("/muscles/{muscle_id}", **DEPRECATED_WRITE)
async def delete_muscle(
    muscle_id: str,
    current_user: models.User = Depends(auth.get_current_root_user),
    db: Session = Depends(database.get_db),
):
    """Root-only: deletes a muscle group and its exercises; 409 if any of them has sets."""
    db_muscle = db.query(models.Muscle).filter(models.Muscle.id == muscle_id).first()
    if not db_muscle:
        raise HTTPException(status_code=404, detail="Muscle not found")
    exercise_ids = [
        row[0]
        for row in db.query(models.Exercise.id)
        .filter(models.Exercise.muscle_id == muscle_id)
        .all()
    ]
    _raise_if_sets_use_exercises(db, exercise_ids, f"Muscle group '{db_muscle.name}'")
    db.delete(db_muscle)
    db.commit()
    return {"message": f"Muscle group '{db_muscle.name}' deleted"}


@router.put("/exercises/{exercise_id}", response_model=schemas.Exercise, **DEPRECATED_WRITE)
async def update_exercise(
    exercise_id: str,
    data: schemas.ExerciseUpdate,
    current_user: models.User = Depends(auth.get_current_root_user),
    db: Session = Depends(database.get_db),
):
    """Root-only: renames an exercise or moves it to a different muscle group."""
    db_exercise = db.query(models.Exercise).filter(models.Exercise.id == exercise_id).first()
    if not db_exercise:
        raise HTTPException(status_code=404, detail="Exercise not found")
    name = data.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Exercise name cannot be empty")
    db_exercise.name = name
    if data.muscle_id and data.muscle_id != db_exercise.muscle_id:
        target_muscle = db.query(models.Muscle).filter(models.Muscle.id == data.muscle_id).first()
        if not target_muscle:
            raise HTTPException(status_code=404, detail="Target muscle not found")
        db_exercise.muscle_id = data.muscle_id
    try:
        db.commit()
        db.refresh(db_exercise)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=400, detail="An exercise with that name already exists")
    return db_exercise


@router.delete("/exercises/{exercise_id}", **DEPRECATED_WRITE)
async def delete_exercise(
    exercise_id: str,
    current_user: models.User = Depends(auth.get_current_root_user),
    db: Session = Depends(database.get_db),
):
    """Root-only: deletes an exercise; 409 if any user has sets for it."""
    db_exercise = db.query(models.Exercise).filter(models.Exercise.id == exercise_id).first()
    if not db_exercise:
        raise HTTPException(status_code=404, detail="Exercise not found")
    _raise_if_sets_use_exercises(db, [db_exercise.id], f"Exercise '{db_exercise.name}'")
    db.delete(db_exercise)
    db.commit()
    return {"message": f"Exercise '{db_exercise.name}' deleted"}


@router.get("/exercises", response_model=List[schemas.ExerciseEntry])
async def get_exercises(
    muscle_id: Optional[str] = None,
    lang: Optional[str] = None,
    accept_language: Optional[str] = Header(None),
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.get_current_user) # Only authenticated users can get exercises
):
    """
    Retrieves a list of exercises, optionally filtered by muscle ID.
    Accessible only by authenticated users. ``display_name`` is in the locale of ``?lang=``,
    else the user's locale, else ``Accept-Language``, else ``en``.
    """
    query = db.query(models.Exercise).outerjoin(models.Muscle).filter(catalog.not_pending())
    if muscle_id:
        query = query.filter(models.Exercise.muscle_id == muscle_id)
    locale = catalog.resolve_locale(lang, current_user.locale, accept_language)
    return _exercise_entries(db, query.all(), locale)


@router.get("/exercises/search", response_model=schemas.ExerciseSearchPage)
async def search_exercises(
    q: str = Query("", max_length=200, description="Words of a name or alias, any language; empty browses"),
    muscle: Optional[str] = Query(None, description="Muscle id or name"),
    equipment: Optional[str] = Query(None, max_length=50, description="Library equipment code, e.g. barbell"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    lang: Optional[str] = None,
    accept_language: Optional[str] = Header(None),
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Search the catalog by name or alias (any language; the request locale ranks first).

    Accent- and case-insensitive; every word must match. Filter by primary ``muscle`` and ``equipment``.
    ``pending`` exercises are returned to root only. Pure read.
    """
    locale = catalog.resolve_locale(lang, current_user.locale, accept_language)
    muscle_id = None
    if muscle:
        found = db.get(models.Muscle, muscle)
        if found is None:
            resolved = catalog.resolve_muscle(db, muscle)
            found = resolved.match if resolved.status == catalog.MATCHED else None
        if found is None:
            raise HTTPException(status_code=404, detail="Muscle not found")
        muscle_id = found.id
    page = catalog.search_exercises(
        db, q, locale, muscle_id=muscle_id, equipment=equipment,
        include_pending=bool(current_user.is_root), limit=limit, offset=offset,
    )
    items = [
        schemas.ExerciseSearchHit.model_validate(hit.exercise).model_copy(
            update={"display_name": hit.display_name, "matched_name": hit.matched_name})
        for hit in page.items
    ]
    return {"items": items, "total": page.total, "limit": limit, "offset": offset}


@router.get("/exercises/resolve", response_model=schemas.ExerciseResolution, response_model_exclude_none=True)
async def resolve_exercise(
    text: str = Query(..., min_length=1, max_length=200),
    muscle: Optional[str] = Query(None, description="Muscle id or name that narrows several matches"),
    lang: Optional[str] = None,
    accept_language: Optional[str] = Header(None),
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Resolve free text to one exercise: ``matched``, ``ambiguous`` (with candidates) or ``unknown``.

    Never creates or changes anything and never guesses: an ambiguous text lists its candidates.
    The text is looked up in the request locale first, then in every locale.
    """
    locale = catalog.resolve_locale(lang, current_user.locale, accept_language)
    muscle_id = None
    if muscle:
        found = db.get(models.Muscle, muscle)
        if found is None:
            resolved = catalog.resolve_muscle(db, muscle)
            found = resolved.match if resolved.status == catalog.MATCHED else None
        if found is None:
            raise HTTPException(status_code=404, detail="Muscle not found")
        muscle_id = found.id
    result = catalog.resolve_exercise(db, text, locale=locale, muscle_id=muscle_id)
    if result.status == catalog.MATCHED:
        return {"status": result.status, "exercise": _exercise_entries(db, [result.match], locale)[0]}
    if result.status == catalog.AMBIGUOUS:
        return {"status": result.status, "candidates": _exercise_entries(db, list(result.candidates), locale)}
    return {"status": result.status}

@router.post("/exercises", response_model=schemas.Exercise, **DEPRECATED_WRITE)
async def create_exercise(
    exercise: schemas.ExerciseCreate,
    current_user: models.User = Depends(auth.get_current_root_user), # Restricted to root users
    db: Session = Depends(database.get_db)
):
    """
    Creates a new exercise.
    This endpoint is restricted to root users.
    """
    # Verify muscle exists
    muscle = db.query(models.Muscle).filter(models.Muscle.id == exercise.muscle_id).first()
    if not muscle:
        raise HTTPException(status_code=404, detail="Muscle not found")

    db_exercise = models.Exercise(name=exercise.name, muscle_id=exercise.muscle_id)
    db.add(db_exercise)
    try:
        db.commit()
        db.refresh(db_exercise)
    except Exception:
        db.rollback()
        raise HTTPException(status_code=400, detail="Exercise with this name already exists")
    return db_exercise

@router.get("/exercises/unique", response_model=List[dict])
async def get_unique_exercises(
    current_user: models.User = Depends(auth.get_current_user),
    locale: str = Depends(request_locale),
    db: Session = Depends(database.get_db)
):
    """
    Get all unique exercises with their set usage count, grouped by muscle.
    """
    rows = (
        db.query(
            models.Exercise,
            func.count(models.ExerciseSet.id).label("usage_count"),
        )
        .outerjoin(models.ExerciseSet, models.ExerciseSet.exercise_id == models.Exercise.id)
        .group_by(models.Exercise.id)
    )
    if not (current_user.is_root == 1 or current_user.email in os.getenv("ROOT_EMAILS", "").split(",")):
        rows = rows.filter(catalog.not_pending())  # other users' raw Calendar text is root's to see
    rows = rows.all()
    names = catalog.display_names_by_id(
        db, locale, exercise_ids=[ex.id for ex, _ in rows], muscle_ids=[ex.muscle_id for ex, _ in rows]
    )
    return [
        {
            "id": ex.id,
            "name": ex.name,
            "display_name": names[ex.id],
            "muscle_id": ex.muscle_id,
            "muscle_name": ex.muscle.name if ex.muscle else "Desconocido",
            "muscle_display_name": names.get(ex.muscle_id, "Desconocido"),
            "usage_count": count,
        }
        for ex, count in rows
    ]

@router.get("/exercises/pending", response_model=List[schemas.PendingExercise])
async def list_pending_exercises(
    current_user: models.User = Depends(auth.get_current_root_user),
    db: Session = Depends(database.get_db),
):
    """Root-only: the unknown exercise names Calendar syncs met, with how much they are used.

    Root approves one (``POST /exercises/{id}/approve``) or merges it into a library exercise
    (``POST /exercises/standardize``).
    """
    rows = (
        db.query(
            models.Exercise,
            func.count(models.ExerciseSet.id),
            func.count(func.distinct(models.Workout.user_id)),
        )
        .outerjoin(models.ExerciseSet, models.ExerciseSet.exercise_id == models.Exercise.id)
        .outerjoin(models.Workout, models.Workout.id == models.ExerciseSet.workout_id)
        .filter(models.Exercise.status == "pending")
        .group_by(models.Exercise.id)
        .order_by(models.Exercise.name)
        .all()
    )
    return [
        schemas.PendingExercise(
            id=ex.id, name=ex.name, muscle_id=ex.muscle_id,
            muscle_name=ex.muscle.name if ex.muscle else None, sets=sets, users=users,
        )
        for ex, sets, users in rows
    ]


@router.post("/exercises/{exercise_id}/approve", response_model=schemas.Exercise)
async def approve_pending_exercise(
    exercise_id: str,
    current_user: models.User = Depends(auth.get_current_root_user),
    db: Session = Depends(database.get_db),
):
    """Root-only: a pending exercise becomes an active custom one (its sets are untouched)."""
    exercise = db.get(models.Exercise, exercise_id)
    if exercise is None:
        raise HTTPException(status_code=404, detail="Exercise not found")
    if not catalog.approve_pending(db, exercise):
        raise HTTPException(status_code=409, detail="Exercise is not pending")
    db.commit()
    db.refresh(exercise)
    return exercise


@router.post("/exercises/cleanup-unused")
async def cleanup_unused_exercises(
    current_user: models.User = Depends(auth.get_current_root_user),
    db: Session = Depends(database.get_db),
):
    """
    Deletes all exercises that have no associated exercise sets (usage_count = 0).
    """
    used_ids = db.query(models.ExerciseSet.exercise_id).distinct()
    unused = db.query(models.Exercise).filter(~models.Exercise.id.in_(used_ids)).all()
    count = len(unused)
    for ex in unused:
        db.delete(ex)
    db.commit()
    return {"deleted": count}


@router.post("/exercises/reset-all", response_model=dict, **DEPRECATED_WRITE)
async def reset_all_data(
    current_user: models.User = Depends(auth.get_current_root_user),
    db: Session = Depends(database.get_db),
):
    """Root-only: wipes the catalog (and every set that uses it) plus the root user's own
    workouts; other users keep their workouts but lose their sets. Resets the sync token."""
    user_workout_ids = (
        db.query(models.Workout.id)
        .filter(models.Workout.user_id == current_user.id)
        .subquery()
    )
    # Every exercise is about to be deleted with a bulk statement that bypasses the ORM
    # cascade, so remove ALL sets (any user's) explicitly. Otherwise other users keep
    # orphan sets pointing at deleted exercises on databases that do not enforce FKs.
    db.query(models.ExerciseSet).delete(synchronize_session=False)
    db.query(models.FitbitData).filter(
        models.FitbitData.workout_id.in_(user_workout_ids)
    ).delete(synchronize_session=False)
    db.query(models.Workout).filter(
        models.Workout.user_id == current_user.id
    ).delete(synchronize_session=False)
    # Mirror the FK `ON DELETE SET NULL` of exercise requests for the same reason.
    db.query(models.ExerciseRequest).update(
        {"muscle_id": None, "exercise_id": None}, synchronize_session=False
    )
    db.query(models.Exercise).delete(synchronize_session=False)
    db.query(models.Muscle).delete(synchronize_session=False)
    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if user_tokens:
        user_tokens.google_calendar_sync_token = None
        user_tokens.selected_calendar_id = None
    db.commit()
    return {"message": "Base de datos limpiada correctamente"}


async def _fetch_and_store_media(exercise: models.Exercise, db: Session, now: datetime) -> None:
    """Look the media up and store it. A field changes only when the API returns a value."""
    muscle_name = exercise.muscle.name if exercise.muscle else None
    v1, v2 = await _fetch_youtube_videos(exercise.name, muscle_name)
    img = await _fetch_pexels_image(exercise.name, muscle_name)
    if v1:
        exercise.video_url_1 = v1
    if v2:
        exercise.video_url_2 = v2
    if img:
        exercise.image_url = img
    # Stamp even when nothing was found, so the next opens do not hit the APIs again.
    exercise.media_fetched_at = now
    db.commit()


@router.get("/exercises/{exercise_id}", response_model=schemas.ExerciseDetail)
async def get_exercise_detail(
    exercise_id: str,
    lang: Optional[str] = None,
    accept_language: Optional[str] = Header(None),
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """One exercise for its detail screen (pure read).

    Muscles come with their role (a legacy exercise has its one primary muscle), info as codes
    and the instruction steps in the request locale, else in English. The locale is ``?lang=``,
    else the user's, else ``Accept-Language``. A ``pending`` exercise is visible to root only.
    """
    locale = catalog.resolve_locale(lang, current_user.locale, accept_language)
    detail = catalog.get_exercise_detail(db, exercise_id, locale)
    if detail is None or (detail.status == "pending" and not current_user.is_root):
        raise HTTPException(status_code=404, detail="Exercise not found")
    return detail


@router.get("/exercises/{exercise_id}/media", response_model=schemas.ExerciseMedia)
async def get_exercise_media(
    exercise_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Return media URLs for an exercise.

    The APIs are called (and the new result returned) only when the exercise was never
    fetched or the last fetch is at least MEDIA_RETRY_WINDOW old; otherwise the stored
    values are returned as they are, even if some are empty (quota protection).
    """
    exercise = db.query(models.Exercise).filter(models.Exercise.id == exercise_id).first()
    if not exercise:
        raise HTTPException(status_code=404, detail="Exercise not found")

    now = _utcnow()
    if exercise.media_fetched_at is None or now - exercise.media_fetched_at >= MEDIA_RETRY_WINDOW:
        await _fetch_and_store_media(exercise, db, now)

    return schemas.ExerciseMedia(
        video_url_1=exercise.video_url_1,
        video_url_2=exercise.video_url_2,
        image_url=exercise.image_url,
    )


@router.post("/exercises/standardize")
async def standardize_exercises(
    data: Dict[str, Any] = Body(...),
    current_user: models.User = Depends(auth.get_current_root_user),
    db: Session = Depends(database.get_db)
):
    """
    Merge multiple exercises into one standard name.
    Expects data: {
        "standard_name": "Press de Banca",
        "exercise_ids_to_merge": ["uuid-1", "uuid-2"],
        "muscle_id": "uuid-muscle"
    }
    """
    standard_name = data.get("standard_name")
    exercise_ids = data.get("exercise_ids_to_merge", [])
    muscle_id = data.get("muscle_id")

    if not standard_name or not exercise_ids or not muscle_id:
        raise HTTPException(status_code=400, detail="Missing required fields")

    # Thin wrapper over the catalog merge: it moves the sets, keeps every old name as an alias (so a
    # Calendar event still written with an old name maps to the standard exercise) and deletes the
    # old rows. Nothing is changed when the merge is refused.
    try:
        standard_ex = db.query(models.Exercise).filter(
            models.Exercise.name == standard_name,
            models.Exercise.muscle_id == muscle_id
        ).first()
        if not standard_ex:
            first = db.get(models.Exercise, exercise_ids[0])
            standard_ex = models.Exercise(name=standard_name, muscle_id=muscle_id)
            if first is not None and first.tracking_type:
                standard_ex.tracking_type = first.tracking_type
            db.add(standard_ex)
            db.flush()
        report = catalog.merge(db, exercise_ids, standard_ex.id)
    except ValueError as err:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(err))
    affected_workout_ids = set(report.workout_ids)

    db.commit()

    # Now, re-sync affected workouts to Google Calendar to update the descriptions
    user_tokens = db.query(models.UserTokens).filter(models.UserTokens.user_id == current_user.id).first()
    if user_tokens and user_tokens.selected_calendar_id:
        # Import update_google_calendar_event locally to avoid circular import if necessary
        from .workouts import update_google_calendar_event
        workouts = db.query(models.Workout).filter(models.Workout.id.in_(affected_workout_ids)).all()
        for w in workouts:
            try:
                update_google_calendar_event(db, user_tokens, w, w.fitbit_data)
            except Exception as e:
                print(f"Error updating calendar for workout {w.id}: {e}")
        db.commit()

    return {"message": f"Successfully merged {len(exercise_ids)} exercises into '{standard_name}'. Updated {len(affected_workout_ids)} workouts."}
