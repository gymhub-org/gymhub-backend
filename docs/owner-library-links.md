# Owner exercises and the library: proposed English aliases

Reviewed by the owner on **2026-12-24**: every high and medium proposal is **approved** and is now in `aliases_en`
of `app/catalog/data/owner-exercises.json`; the two low ones are **rejected**; the "none" rows stay custom. No muscle moves.

## What this is

The importer links an existing exercise to a free-exercise-db entry only when the **normalized English name
or an alias in any locale matches exactly** and the exercise's muscle is one of the entry's primary groups.
Before the approved aliases, 18 of the 60 owner exercises linked (30%); with them 46 of 60 link (77%). The other 42 do not because the 2b English names are not the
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

The **Sets** column was filled on 2026-12-24 from a restored copy of production with the 2b mapping applied, with this query:

```sql
SELECT e.name, COUNT(s.id) AS sets
FROM exercises e LEFT JOIN exercise_sets s ON s.exercise_id = e.id
GROUP BY e.name ORDER BY sets DESC;
```

## Proposals

### Abs (abdomen)

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason | Decision (2026-12-24) |
|---|---|---|---|---|---|---|
| abdominales balanceo piernas / Leg Raise | 28 | Hanging Leg Raise | body only | medium | The library has only hanging and flat-bench leg raises; the swing-legs description fits the hanging one best. Alternative: Flat Bench Lying Leg Raise (low). | approved |
| abdominales en la maquina / Machine Crunch | 29 | Ab Crunch Machine | machine | high | Same movement and equipment. | approved |
| crunch / Crunch | 28 | Crunches | body only | high | Plain floor crunch. | approved |

### Biceps

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason | Decision (2026-12-24) |
|---|---|---|---|---|---|---|
| curl polea / Cable Curl | 74 | Standing Biceps Cable Curl | cable | medium | The generic standing cable curl. Others (High Cable Curls, Standing One-Arm Cable Curl) are variants. Includes the folded-in `polea baja`. | approved |
| mancuernas / Dumbbell Curl | 54 | Dumbbell Bicep Curl | dumbbell | high | The plain dumbbell curl. | approved |
| martillo / Hammer Curl | 61 | Hammer Curls | dumbbell | high | Same movement. This is one of the 3 possible duplicates (see below). | approved |

### Quadriceps

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason | Decision (2026-12-24) |
|---|---|---|---|---|---|---|
| extension de cuadriceps / Leg Extension | 26 | Leg Extensions | machine | high | Same movement; the library name is plural. Possible duplicate (see below). | approved |
| zancadas / Lunge | 25 | Dumbbell Lunges | dumbbell | medium | The owner's name does not say the implement; dumbbell is the common gym one. Alternative: Barbell Lunge (low). | approved |

### Back (espalda)

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason | Decision (2026-12-24) |
|---|---|---|---|---|---|---|
| jalon agarre largo / Lat Pulldown (Wide Grip) | 58 | Wide-Grip Lat Pulldown | cable | high | Same grip and movement. | approved |
| jalon agarre corto / Lat Pulldown (Close Grip) | 58 | Close-Grip Front Lat Pulldown | cable | high | Same grip and movement. | approved |
| jalon agarre neutro / Lat Pulldown (Neutral Grip) | 61 | V-Bar Pulldown | cable | low | A V-bar is a neutral grip, but it is a different attachment from the owner's handle. Fine to leave as none. | rejected |
| remo agarre neutro / Seated Cable Row (Neutral Grip) | 50 | Seated Cable Rows | cable | medium | The library has ONE seated cable row for all grips; I propose the neutral one as the default. | approved |
| remo agarre corto / Seated Cable Row (Close Grip) | 74 | none | | | Same library entry as the neutral grip; only one variant can link. | none: stays custom |
| remo agarre largo / Seated Cable Row (Wide Grip) | 52 | none | | | Same reason. Elevated Cable Rows (lats) is a different movement. | none: stays custom |
| remo discos agarre corto / Plate-Loaded Row | 50 | Leverage Iso Row | machine | low | Closest plate-loaded machine row in the library (lats). Alternatives: Leverage High Row, Lying T-Bar Row (middle back). | rejected |
| unilateral maquina con discos / Plate-Loaded One-Arm Row | 48 | none | | | The one-arm rows in the library are dumbbell, kettlebell or barbell, not a plate-loaded machine. `One-Arm Dumbbell Row` is already linked to `remo unilateral`. | none: stays custom |
| lumbares / Back Extension | 52 | Hyperextensions (Back Extensions) | other | high | Same movement. | approved |
| peso muerto / Deadlift | 49 | none | | | The library's Barbell Deadlift has glutes, hamstrings and quadriceps as primary, **not back**, so it cannot link to an exercise filed under espalda. In-group entries (Deficit Deadlift, Axle Deadlift) are different lifts. To link it, the owner would have to move `peso muerto` to another muscle group: a decision for you, not a default. | none: stays custom |

### Hamstrings (femoral)

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason | Decision (2026-12-24) |
|---|---|---|---|---|---|---|
| curl de femoral / Lying Leg Curl | 37 | Lying Leg Curls | machine | high | Same movement; plural. Possible duplicate (see below). | approved |

### Calves (gemelos)

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason | Decision (2026-12-24) |
|---|---|---|---|---|---|---|
| gemelos en maquina / Machine Calf Raise | 26 | Standing Calf Raises | machine | medium | The machine standing calf raise. Alternative: Seated Calf Raise (machine), which is a different exercise. | approved |

### Glutes (gluteo)

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason | Decision (2026-12-24) |
|---|---|---|---|---|---|---|
| hiptrust / Hip Thrust | 8 | Barbell Hip Thrust | barbell | high | Same movement; the library has only the barbell version. | approved |
| bulgaras / Bulgarian Split Squat | 8 | none | | | The library's split squats are filed under quadriceps, not glutes, so they cannot link. | none: stays custom |
| Step Up mancuernas / Dumbbell Step-Up | 0 | none | | | `Dumbbell Step Ups` exists but is filed under quadriceps, the owner's is under glutes. Same blocker as above. | none: stays custom |
| Step Up polea / Cable Step-Up | 0 | none | | | The library has no cable step-up. | none: stays custom |

### Shoulders (hombro)

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason | Decision (2026-12-24) |
|---|---|---|---|---|---|---|
| elevaciones laterales / Lateral Raise | 55 | Side Lateral Raise | dumbbell | high | The standard dumbbell lateral raise. | approved |
| press militar / Overhead Press | 59 | Standing Military Press | barbell | medium | The standing barbell press. Alternatives: Barbell Shoulder Press, Dumbbell Shoulder Press. | approved |
| press militar maquina / Machine Shoulder Press | 46 | Machine Shoulder (Military) Press | machine | high | Same movement and equipment. | approved |
| rueda / Ab Wheel Rollout | 44 | none | | | The library's Ab Roller / Barbell Ab Rollout are abs. `rueda` is filed under hombro (kept on purpose in 2b), so it cannot link. If you move it to abdomen, **Ab Roller** (other) is a high-confidence match. | none: stays custom |

### Chest (pecho)

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason | Decision (2026-12-24) |
|---|---|---|---|---|---|---|
| press banca / Bench Press | 51 | Barbell Bench Press - Medium Grip | barbell | high | The standard barbell bench press. | approved |
| pecho alto / Incline Bench Press | 45 | Barbell Incline Bench Press - Medium Grip | barbell | high | The standard barbell incline press. | approved |
| pecho alto maquina / Incline Machine Press | 49 | Leverage Incline Chest Press | machine | medium | Closest machine incline press. | approved |
| Pecho alto Hummer / Hammer Strength Incline Press | 26 | none | | | Hammer Strength is a plate-loaded machine brand; Leverage Incline Chest Press is the closest and is already proposed above, and only one exercise can take it. Choose which of the two should link, or neither. | none: stays custom |
| pecho plano hummer / Hammer Strength Chest Press | 3 | Leverage Chest Press | machine | medium | Closest machine chest press. | approved |
| pecho plano / Pec Deck Fly | 60 | Butterfly | machine | medium | "Butterfly" is the library's name for the pec deck machine fly. | approved |
| pecho bajo unilateral polea / Single-Arm Low Cable Fly | 45 | Single-Arm Cable Crossover | cable | medium | One-arm cable fly; the library does not say low. | approved |

### Triceps

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason | Decision (2026-12-24) |
|---|---|---|---|---|---|---|
| polea / Cable Pushdown | 73 | Triceps Pushdown | cable | high | The plain cable pushdown. | approved |
| polea barra / Straight-Bar Pushdown | 46 | none | | | The library has rope, V-bar and reverse-grip pushdowns, no straight bar. `Triceps Pushdown` is taken by `polea`. | none: stays custom |
| polea barra z / EZ-Bar Pushdown | 42 | none | | | No EZ-bar pushdown in the library. | none: stays custom |
| press frances / Skull Crusher | 42 | EZ-Bar Skullcrusher | e-z curl bar | medium | The lying EZ-bar extension, same movement. Alternative: Lying Triceps Press. | approved |
| trofeo / Overhead Dumbbell Triceps Extension | 50 | Standing Dumbbell Triceps Extension | dumbbell | medium | The overhead dumbbell extension. | approved |
| trofeo en polea / Overhead Cable Triceps Extension | 46 | Cable Rope Overhead Triceps Extension | cable | high | Same movement. | approved |

### Cardio

| Owner (es / en) | Sets | Proposed library name(s) | Equipment | Confidence | Reason | Decision (2026-12-24) |
|---|---|---|---|---|---|---|
| cardio / Cardio | 18 | none | | | A generic bucket for health-synced activity, not an exercise; it stays custom (the import never touches it). | none: stays custom |
## The three possible duplicates

The importer found these three library entries that look like an owner exercise (name similarity >= 0.90,
same muscle) but do not link, because the names differ only by a plural. Left alone, the import creates a
second exercise for each. **Resolved 2026-12-24:** the owner approved the three aliases, so they link.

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
