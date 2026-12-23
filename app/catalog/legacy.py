"""Static vocabulary of the 10 muscle groups GymHub has always had (catalog spec 2.8).

``(slug, English name, Spanish aliases, English aliases)`` per Spanish muscle name. The Spanish
aliases are the ones the Calendar parser used to hardcode (``MUSCLE_ALIASES``) plus the plural.
"""

MUSCLES: dict[str, tuple[str, str, tuple[str, ...], tuple[str, ...]]] = {
    "pecho": ("chest", "chest", ("pechos",), ("pecs",)),
    "hombro": ("shoulders", "shoulders", ("hombros",), ("shoulder", "delts")),
    "triceps": ("triceps", "triceps", (), ("tricep",)),
    "biceps": ("biceps", "biceps", ("buceps",), ("bicep",)),
    "espalda": ("back", "back", ("espaldas",), ()),
    "abdomen": ("abs", "abs", ("abdominales", "abdominal"), ("abdominals", "ab", "core")),
    "gluteos": ("glutes", "glutes", ("gluteo",), ("glute",)),
    "femoral": ("hamstrings", "hamstrings", ("femorales", "isquios"), ("hamstring",)),
    "cuadriceps": ("quadriceps", "quadriceps", ("cuadricep",), ("quads", "quad", "quadricep")),
    "gemelos": ("calves", "calves", ("gemelo", "pantorrillas"), ("calf",)),
}

