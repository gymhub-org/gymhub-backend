"""TCX (Garmin TrainingCenterDatabase v2) route parsing, shared by providers."""
import logging

import defusedxml.ElementTree as ET

from .dto import RoutePoint

logger = logging.getLogger(__name__)

_NS = {"tcx": "http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2"}


def parse_route(xml_text: str) -> list[RoutePoint]:
    """Return the GPS points of a TCX document.

    Trackpoints without a ``Position`` are skipped: a TCX export can answer 200
    with a skeleton or time-only trackpoints, so only real positions count as GPS.
    Malformed XML yields an empty route.
    """
    try:
        root = ET.fromstring(xml_text)
    except (ET.ParseError, ValueError):
        logger.warning("TCX XML parse failed")
        return []

    points: list[RoutePoint] = []
    for trackpoint in root.findall(".//tcx:Trackpoint", _NS):
        position = trackpoint.find("tcx:Position", _NS)
        if position is None:
            continue
        lat = position.find("tcx:LatitudeDegrees", _NS)
        lon = position.find("tcx:LongitudeDegrees", _NS)
        if lat is None or lon is None:
            continue
        elevation = trackpoint.find("tcx:AltitudeMeters", _NS)
        try:
            points.append(
                RoutePoint(
                    float(lat.text),
                    float(lon.text),
                    float(elevation.text) if elevation is not None else None,
                )
            )
        except (TypeError, ValueError):
            continue
    return points
