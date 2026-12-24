# Owner exercises and the library: proposed English aliases

For owner review. **Nothing here is applied**: `app/catalog/data/owner-exercises.json` is untouched.

## What this is

The importer links an existing exercise to a free-exercise-db entry only when the **normalized English name
or an alias in any locale matches exactly** and the exercise's muscle is one of the entry's primary groups.
Today 18 of the 60 owner exercises link (30%). The other 42 do not because the 2b English names are not the
library's names ("Bench Press" vs "Barbell Bench Press - Medium Grip").

Approving a row below means adding the library name to that exercise's `aliases_en` in the mapping file.
The owner's exercise then keeps its name, muscle, slug, sets and tracking type and gains the library's
info, instructions and muscle roles. Rejecting a row (or "none") leaves the exercise as a custom one.

Rules I followed:

- **Same muscle group only** (the library entry's primary groups must include the exercise's muscle).
- **One owner exercise per library entry.** If two exercises carry the same alias, the importer reports a
  conflict and links neither. So where several grip variants map to one library entry, only one is proposed.
- Confidence: **high** = same movement and same equipment; **medium** = same movement, equipment or
  variant is a judgement call; **low** = closest thing the library has.

## Set counts

I have no access to the production data, so the **Sets** column is left for you to fill from the restored copy:

```sql
SELECT e.name, COUNT(s.id) AS sets
FROM exercises e LEFT JOIN exercise_sets s ON s.exercise_id = e.id
GROUP BY e.name ORDER BY sets DESC;
```

## Proposals

### Abs (abdomen)

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason |
|---|---|---|---|---|---|
| abdominales balanceo piernas / Leg Raise | | Hanging Leg Raise | body only | medium | The library has only hanging and flat-bench leg raises; the swing-legs description fits the hanging one best. Alternative: Flat Bench Lying Leg Raise (low). |
| abdominales en la maquina / Machine Crunch | | Ab Crunch Machine | machine | high | Same movement and equipment. |
| crunch / Crunch | | Crunches | body only | high | Plain floor crunch. |

### Biceps

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason |
|---|---|---|---|---|---|
| curl polea / Cable Curl | | Standing Biceps Cable Curl | cable | medium | The generic standing cable curl. Others (High Cable Curls, Standing One-Arm Cable Curl) are variants. Includes the folded-in `polea baja`. |
| mancuernas / Dumbbell Curl | | Dumbbell Bicep Curl | dumbbell | high | The plain dumbbell curl. |
| martillo / Hammer Curl | | Hammer Curls | dumbbell | high | Same movement. This is one of the 3 possible duplicates (see below). |

### Quadriceps

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason |
|---|---|---|---|---|---|
| extension de cuadriceps / Leg Extension | | Leg Extensions | machine | high | Same movement; the library name is plural. Possible duplicate (see below). |
| zancadas / Lunge | | Dumbbell Lunges | dumbbell | medium | The owner's name does not say the implement; dumbbell is the common gym one. Alternative: Barbell Lunge (low). |

### Back (espalda)

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason |
|---|---|---|---|---|---|
| jalon agarre largo / Lat Pulldown (Wide Grip) | | Wide-Grip Lat Pulldown | cable | high | Same grip and movement. |
| jalon agarre corto / Lat Pulldown (Close Grip) | | Close-Grip Front Lat Pulldown | cable | high | Same grip and movement. |
| jalon agarre neutro / Lat Pulldown (Neutral Grip) | | V-Bar Pulldown | cable | low | A V-bar is a neutral grip, but it is a different attachment from the owner's handle. Fine to leave as none. |
| remo agarre neutro / Seated Cable Row (Neutral Grip) | | Seated Cable Rows | cable | medium | The library has ONE seated cable row for all grips; I propose the neutral one as the default. |
| remo agarre corto / Seated Cable Row (Close Grip) | | none | | | Same library entry as the neutral grip; only one variant can link. |
| remo agarre largo / Seated Cable Row (Wide Grip) | | none | | | Same reason. Elevated Cable Rows (lats) is a different movement. |
| remo discos agarre corto / Plate-Loaded Row | | Leverage Iso Row | machine | low | Closest plate-loaded machine row in the library (lats). Alternatives: Leverage High Row, Lying T-Bar Row (middle back). |
| unilateral maquina con discos / Plate-Loaded One-Arm Row | | none | | | The one-arm rows in the library are dumbbell, kettlebell or barbell, not a plate-loaded machine. `One-Arm Dumbbell Row` is already linked to `remo unilateral`. |
| lumbares / Back Extension | | Hyperextensions (Back Extensions) | other | high | Same movement. |
| peso muerto / Deadlift | | none | | | The library's Barbell Deadlift has glutes, hamstrings and quadriceps as primary, **not back**, so it cannot link to an exercise filed under espalda. In-group entries (Deficit Deadlift, Axle Deadlift) are different lifts. To link it, the owner would have to move `peso muerto` to another muscle group: a decision for you, not a default. |

### Hamstrings (femoral)

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason |
|---|---|---|---|---|---|
| curl de femoral / Lying Leg Curl | | Lying Leg Curls | machine | high | Same movement; plural. Possible duplicate (see below). |

### Calves (gemelos)

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason |
|---|---|---|---|---|---|
| gemelos en maquina / Machine Calf Raise | | Standing Calf Raises | machine | medium | The machine standing calf raise. Alternative: Seated Calf Raise (machine), which is a different exercise. |

### Glutes (gluteo)

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason |
|---|---|---|---|---|---|
| hiptrust / Hip Thrust | | Barbell Hip Thrust | barbell | high | Same movement; the library has only the barbell version. |
| bulgaras / Bulgarian Split Squat | | none | | | The library's split squats are filed under quadriceps, not glutes, so they cannot link. |
| Step Up mancuernas / Dumbbell Step-Up | | none | | | `Dumbbell Step Ups` exists but is filed under quadriceps, the owner's is under glutes. Same blocker as above. |
| Step Up polea / Cable Step-Up | | none | | | The library has no cable step-up. |

### Shoulders (hombro)

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason |
|---|---|---|---|---|---|
| elevaciones laterales / Lateral Raise | | Side Lateral Raise | dumbbell | high | The standard dumbbell lateral raise. |
| press militar / Overhead Press | | Standing Military Press | barbell | medium | The standing barbell press. Alternatives: Barbell Shoulder Press, Dumbbell Shoulder Press. |
| press militar maquina / Machine Shoulder Press | | Machine Shoulder (Military) Press | machine | high | Same movement and equipment. |
| rueda / Ab Wheel Rollout | | none | | | The library's Ab Roller / Barbell Ab Rollout are abs. `rueda` is filed under hombro (kept on purpose in 2b), so it cannot link. If you move it to abdomen, **Ab Roller** (other) is a high-confidence match. |

### Chest (pecho)

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason |
|---|---|---|---|---|---|
| press banca / Bench Press | | Barbell Bench Press - Medium Grip | barbell | high | The standard barbell bench press. |
| pecho alto / Incline Bench Press | | Barbell Incline Bench Press - Medium Grip | barbell | high | The standard barbell incline press. |
| pecho alto maquina / Incline Machine Press | | Leverage Incline Chest Press | machine | medium | Closest machine incline press. |
| Pecho alto Hummer / Hammer Strength Incline Press | | none | | | Hammer Strength is a plate-loaded machine brand; Leverage Incline Chest Press is the closest and is already proposed above, and only one exercise can take it. Choose which of the two should link, or neither. |
| pecho plano hummer / Hammer Strength Chest Press | | Leverage Chest Press | machine | medium | Closest machine chest press. |
| pecho plano / Pec Deck Fly | | Butterfly | machine | medium | "Butterfly" is the library's name for the pec deck machine fly. |
| pecho bajo unilateral polea / Single-Arm Low Cable Fly | | Single-Arm Cable Crossover | cable | medium | One-arm cable fly; the library does not say low. |

### Triceps

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason |
|---|---|---|---|---|---|
| polea / Cable Pushdown | | Triceps Pushdown | cable | high | The plain cable pushdown. |
| polea barra / Straight-Bar Pushdown | | none | | | The library has rope, V-bar and reverse-grip pushdowns, no straight bar. `Triceps Pushdown` is taken by `polea`. |
| polea barra z / EZ-Bar Pushdown | | none | | | No EZ-bar pushdown in the library. |
| press frances / Skull Crusher | | EZ-Bar Skullcrusher | e-z curl bar | medium | The lying EZ-bar extension, same movement. Alternative: Lying Triceps Press. |
| trofeo / Overhead Dumbbell Triceps Extension | | Standing Dumbbell Triceps Extension | dumbbell | medium | The overhead dumbbell extension. |
| trofeo en polea / Overhead Cable Triceps Extension | | Cable Rope Overhead Triceps Extension | cable | high | Same movement. |

### Cardio

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason |
|---|---|---|---|---|---|
| cardio / Cardio | | none | | | A generic bucket for health-synced activity, not an exercise; it stays custom (the import never touches it). |

## The three possible duplicates

The importer found these three library entries that look like an owner exercise (name similarity >= 0.90,
same muscle) but do not link, because the names differ only by a plural. Left alone, the import creates a
second exercise for each.

| Library entry | Owner exercise | Recommendation |
|---|---|---|
| Hammer Curls | Hammer Curl (`martillo`) | **Alias it** (rows above, high). It then links instead of duplicating. |
| Leg Extensions | Leg Extension (`extension de cuadriceps`) | **Alias it** (high). |
| Lying Leg Curls | Lying Leg Curl (`curl de femoral`) | **Alias it** (high). |

**Order matters:** add the aliases *before* applying the import in production. If the import is applied first,
the three library copies exist next to the owner's exercises and have to be folded together afterwards with
`merge`.

## Summary

| | Rows |
|---|---|
| Proposed with high confidence | 16 |
| Proposed with medium confidence | 12 |
| Proposed with low confidence | 2 |
| None | 12 |

If every high and medium row were approved, the link rate would go from 18/60 (30%) to 46/60 (77%), above
the 60% line of the spec.
