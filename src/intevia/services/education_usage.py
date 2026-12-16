"""Read organisation-wide logical text usage for an already authorised internal caller."""

from django.db import connections

from core import models


# Start at storage, never at a release, delivery or document reference.
# An erased definition loses its detail and an erased SAVE loses its body.
_TOTALS = """
WITH owner AS (
    SELECT id, platform_root FROM public.core_livingorganism WHERE organism_id = %s
), curricula AS (
    SELECT c.id FROM public.core_curriculum c JOIN owner o ON o.id = c.organisation_id
), places AS (
    SELECT p.id, c.course_id
      FROM public.core_courseplacement p
      JOIN public.core_course c ON c.id = p.course_id
      JOIN public.core_curriculumversion v ON v.id = p.introduced_in_id
      JOIN curricula a ON a.id = v.curriculum_id
     WHERE NOT EXISTS (SELECT FROM public.core_courseremoval r WHERE r.placement_id = p.id)
), sources AS (
    SELECT p.id, octet_length(convert_to(v.course_name, 'UTF8'))::bigint
                 + octet_length(convert_to(v.course_description, 'UTF8'))
                 + octet_length(convert_to(v.course_learning_objectives, 'UTF8'))
                 + octet_length(convert_to(d.audience, 'UTF8')) AS bytes
      FROM places p JOIN public.core_courseversiondetail d ON d.placement_id = p.id
      JOIN public.core_courseversion v ON v.id = d.version_id
    UNION ALL
    SELECT p.id, a.source_bytes
      FROM places p JOIN public.core_coursesession s ON s.placement_id = p.id
      JOIN public.core_sessionact a ON a.session_id = s.id AND a.kind = 'SAVE'
      JOIN public.core_sessionbody b ON b.version_id = a.id
), library AS (
    SELECT coalesce(sum(octet_length(convert_to(v.content, 'UTF8'))), 0) AS bytes
      FROM owner o JOIN public.core_librarydocument d ON d.organisation_id = o.id
      JOIN public.core_librarydocumentversion b ON b.document_id = d.resource_id
      JOIN public.core_libraryresourceversion v ON v.id = b.version_id
)
SELECT o.platform_root, (SELECT count(*) FROM curricula), library.bytes, p.course_id, coalesce(t.total, 0)
  FROM owner o CROSS JOIN library LEFT JOIN places p ON true
  LEFT JOIN (SELECT id, sum(bytes) AS total FROM sources GROUP BY id) t ON t.id = p.id
 ORDER BY p.course_id
"""


def _measure(value, level, root):
    return {"value": value, "level": None if root else level,
            "status": "unlimited" if root else "within" if value <= level else "above"}


def organisation_usage(organisation):
    if not isinstance(organisation, models.LivingOrganism) or organisation._state.adding:
        raise ValueError("An admitted organisation is required.")
    with connections[organisation._state.db].cursor() as cursor:
        cursor.execute(_TOTALS, [organisation.organism_id])
        rows = cursor.fetchall()
    if not rows:
        raise models.LivingOrganism.DoesNotExist
    root, count, library = rows[0][:3]
    courses = {key: _measure(int(total), 1_000_000, root) for _, _, _, key, total in rows if key is not None}
    return {
        "curricula": _measure(count, 1, root),
        "courses": _measure(len(courses), 3, root),
        "course_bytes": courses,
        "education_bytes": _measure(sum(item["value"] for item in courses.values()), 5_000_000, root),
        "library_bytes": _measure(int(library), 50_000_000, root),
    }
