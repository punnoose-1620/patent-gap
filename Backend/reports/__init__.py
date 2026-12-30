"""
Patent Gap PDF report framework.

Public builders (return PDF bytes):

- ``build_patent_vs_infringement_report(case_id, infringement_id)``
- ``build_products_patents_infringements_report(case_id, hit_kind=...)``
- ``build_whats_new_report(user_id, folder_id=...)``
- ``build_patent_reports(case_ids, patent_ids)`` (returns PDF bytes and title)
- ``render_patent_report_groups(groups)`` for a saved paged admin report
"""

from reports.builders import (
    PatentReportsNotFound,
    build_patent_reports,
    build_patent_vs_infringement_report,
    build_products_patents_infringements_report,
    build_whats_new_report,
)

__all__ = [
    'PatentReportsNotFound',
    'build_patent_reports',
    'build_patent_vs_infringement_report',
    'build_products_patents_infringements_report',
    'build_whats_new_report',
]
