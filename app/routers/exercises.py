import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Body
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import auth, database, models, schemas

logger = logging.getLogger(__name__)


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


@router.get("/muscles", response_model=List[schemas.Muscle])
async def get_muscles(db: Session = Depends(database.get_db)):
    """Retrieves a list of all available muscle groups (pure read)."""
    return db.query(models.Muscle).all()


@router.post("/muscles", response_model=schemas.Muscle)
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


@router.put("/muscles/{muscle_id}", response_model=schemas.Muscle)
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


@router.delete("/muscles/{muscle_id}")
async def delete_muscle(
    muscle_id: str,
    current_user: models.User = Depends(auth.get_current_root_user),
    db: Session = Depends(database.get_db),
):
    """Root-only: deletes a muscle group and all its exercises (cascade)."""
    db_muscle = db.query(models.Muscle).filter(models.Muscle.id == muscle_id).first()
    if not db_muscle:
        raise HTTPException(status_code=404, detail="Muscle not found")
    db.delete(db_muscle)
    db.commit()
    return {"message": f"Muscle group '{db_muscle.name}' deleted"}


@router.put("/exercises/{exercise_id}", response_model=schemas.Exercise)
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


@router.delete("/exercises/{exercise_id}")
async def delete_exercise(
    exercise_id: str,
    current_user: models.User = Depends(auth.get_current_root_user),
    db: Session = Depends(database.get_db),
):
    """Root-only: deletes an exercise and all its associated sets (cascade)."""
    db_exercise = db.query(models.Exercise).filter(models.Exercise.id == exercise_id).first()
    if not db_exercise:
        raise HTTPException(status_code=404, detail="Exercise not found")
    db.delete(db_exercise)
    db.commit()
    return {"message": f"Exercise '{db_exercise.name}' deleted"}


@router.get("/exercises", response_model=List[schemas.Exercise])
async def get_exercises(
    muscle_id: Optional[str] = None,
    db: Session = Depends(database.get_db),
    current_user: models.User = Depends(auth.get_current_user) # Only authenticated users can get exercises
):
    """
    Retrieves a list of exercises, optionally filtered by muscle ID.
    Accessible only by authenticated users.
    """
    query = db.query(models.Exercise).outerjoin(models.Muscle)
    if muscle_id:
        query = query.filter(models.Exercise.muscle_id == muscle_id)
    return query.all()

@router.post("/exercises", response_model=schemas.Exercise)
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
        .all()
    )
    return [
        {
            "id": ex.id,
            "name": ex.name,
            "muscle_id": ex.muscle_id,
            "muscle_name": ex.muscle.name if ex.muscle else "Desconocido",
            "usage_count": count,
        }
        for ex, count in rows
    ]

@router.post("/exercises/cleanup-unused")
async def cleanup_unused_exercises(
    current_user: models.User = Depends(auth.get_current_user),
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


@router.post("/exercises/reset-all", response_model=dict)
async def reset_all_data(
    current_user: models.User = Depends(auth.get_current_root_user),
    db: Session = Depends(database.get_db),
):
    """Root-only: wipes all workouts, exercises, and muscles; resets the sync token."""
    user_workout_ids = (
        db.query(models.Workout.id)
        .filter(models.Workout.user_id == current_user.id)
        .subquery()
    )
    db.query(models.ExerciseSet).filter(
        models.ExerciseSet.workout_id.in_(user_workout_ids)
    ).delete(synchronize_session=False)
    db.query(models.FitbitData).filter(
        models.FitbitData.workout_id.in_(user_workout_ids)
    ).delete(synchronize_session=False)
    db.query(models.Workout).filter(
        models.Workout.user_id == current_user.id
    ).delete(synchronize_session=False)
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


@router.post("/exercises/reset-and-resync", response_model=dict)
async def reset_exercises_and_force_resync(
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """
    Deletes all exercise sets from the current user's workouts and removes
    exercises that are no longer referenced by any set. Also resets the
    Google Calendar sync token so the next sync performs a full re-import.
    """
    user_workout_ids = (
        db.query(models.Workout.id)
        .filter(models.Workout.user_id == current_user.id)
        .subquery()
    )
    deleted_sets = (
        db.query(models.ExerciseSet)
        .filter(models.ExerciseSet.workout_id.in_(user_workout_ids))
        .delete(synchronize_session=False)
    )

    used_ids = db.query(models.ExerciseSet.exercise_id).distinct()
    deleted_exercises = (
        db.query(models.Exercise)
        .filter(~models.Exercise.id.in_(used_ids))
        .delete(synchronize_session=False)
    )

    user_tokens = (
        db.query(models.UserTokens)
        .filter(models.UserTokens.user_id == current_user.id)
        .first()
    )
    if user_tokens:
        user_tokens.google_calendar_sync_token = None

    db.commit()
    return {
        "deleted_sets": deleted_sets,
        "deleted_exercises": deleted_exercises,
        "message": "Ejercicios eliminados. Sincroniza para reimportar desde Google Calendar.",
    }


async def _refresh_media_in_background(exercise_id: str, now: datetime) -> None:
    """Refresh stale media with its own DB session (the request session is already closed).

    Each field is replaced only when the APIs return a value; a stored URL is never
    overwritten with None. Errors are logged, never raised.
    """
    db = database.SessionLocal()
    try:
        exercise = db.query(models.Exercise).filter(models.Exercise.id == exercise_id).first()
        if not exercise:
            return
        muscle_name = exercise.muscle.name if exercise.muscle else None
        v1, v2 = await _fetch_youtube_videos(exercise.name, muscle_name)
        img = await _fetch_pexels_image(exercise.name, muscle_name)
        if v1:
            exercise.video_url_1 = v1
        if v2:
            exercise.video_url_2 = v2
        if img:
            exercise.image_url = img
        exercise.media_fetched_at = now
        db.commit()
    except Exception:
        logger.exception("Background media refresh failed for exercise %s", exercise_id)
        db.rollback()
    finally:
        db.close()


@router.get("/exercises/{exercise_id}/media", response_model=schemas.ExerciseMedia)
async def get_exercise_media(
    exercise_id: str,
    background_tasks: BackgroundTasks,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(database.get_db),
):
    """Return media URLs for an exercise (cache-aside, stale-while-revalidate).

    - Nothing stored, or fields missing and the last lookup is older than
      MEDIA_RETRY_WINDOW (or never happened): fetch synchronously and store.
    - Everything stored and fresh: return it, no external call.
    - Everything stored but stale: return it now and refresh in the background.
    - Fields missing but looked up recently: return what is stored, no external call.
    """
    exercise = db.query(models.Exercise).filter(models.Exercise.id == exercise_id).first()
    if not exercise:
        raise HTTPException(status_code=404, detail="Exercise not found")

    all_present = (
        exercise.video_url_1 is not None
        and exercise.video_url_2 is not None
        and exercise.image_url is not None
    )
    now = _utcnow()
    retry_due = (
        exercise.media_fetched_at is None
        or now - exercise.media_fetched_at >= MEDIA_RETRY_WINDOW
    )

    if not all_present and retry_due:
        muscle_name = exercise.muscle.name if exercise.muscle else None

        if exercise.video_url_1 is None or exercise.video_url_2 is None:
            v1, v2 = await _fetch_youtube_videos(exercise.name, muscle_name)
            if v1 and exercise.video_url_1 is None:
                exercise.video_url_1 = v1
            if v2 and exercise.video_url_2 is None:
                exercise.video_url_2 = v2

        if exercise.image_url is None:
            exercise.image_url = await _fetch_pexels_image(exercise.name, muscle_name)

        # Stamp even when nothing was found, so the next opens do not hit the APIs again.
        exercise.media_fetched_at = now
        db.commit()
        media = _media_of(exercise)
    else:
        media = _media_of(exercise)
        if all_present and retry_due:
            # Claim the refresh first so concurrent requests do not schedule duplicates.
            exercise.media_fetched_at = now
            db.commit()
            background_tasks.add_task(_refresh_media_in_background, exercise_id, now)

    return media


def _media_of(exercise: models.Exercise) -> schemas.ExerciseMedia:
    return schemas.ExerciseMedia(
        video_url_1=exercise.video_url_1,
        video_url_2=exercise.video_url_2,
        image_url=exercise.image_url,
    )


@router.post("/exercises/standardize")
async def standardize_exercises(
    data: Dict[str, Any] = Body(...),
    current_user: models.User = Depends(auth.get_current_user),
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

    # Check if standard exercise already exists
    standard_ex = db.query(models.Exercise).filter(
        models.Exercise.name == standard_name,
        models.Exercise.muscle_id == muscle_id
    ).first()

    if not standard_ex:
        standard_ex = models.Exercise(name=standard_name, muscle_id=muscle_id)
        db.add(standard_ex)
        db.flush()

    # Find all exercise sets pointing to the old exercises
    affected_sets = db.query(models.ExerciseSet).filter(models.ExerciseSet.exercise_id.in_(exercise_ids)).all()
    affected_workout_ids = set()

    for es in affected_sets:
        es.exercise_id = standard_ex.id
        affected_workout_ids.add(es.workout_id)

    # Delete old exercises (if they are not the standard one we just found/created)
    ids_to_delete = [eid for eid in exercise_ids if eid != standard_ex.id]
    if ids_to_delete:
        db.query(models.Exercise).filter(models.Exercise.id.in_(ids_to_delete)).delete(synchronize_session=False)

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
