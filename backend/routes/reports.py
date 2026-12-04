"""
routes/reports.py

Wraps the ReportLab PDF generation engine (reports/report_generator.py)
behind POST /reports/generate with exact/contains company lookup and
temporary-file cleanup via BackgroundTasks.
"""

import os
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from reports.report_generator import (
    AmbiguousCompanyError,
    CompanyNotFoundError,
    build_report,
    clean_download_filename,
)

router = APIRouter()


class ReportGenerateRequest(BaseModel):
    company_name: Optional[str] = None


def _cleanup_temp_file(path: str) -> None:
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


@router.post("/reports/generate")
def generate_report(req: ReportGenerateRequest, background_tasks: BackgroundTasks):
    """
    Generates a decision-support Scope 3 A4 PDF report using ReportLab.
    - When company_name is omitted/empty, builds a 1-2 page portfolio model summary.
    - When company_name is supplied, performs exact then contains lookup:
      * 0 matches -> HTTP 404
      * >1 non-exact matches -> HTTP 409 with {"detail": ..., "candidates": [...]}
      * 1 match -> 2-page company report with live _calculate_single_prediction output.
    Writes to a temporary file and removes it via BackgroundTasks after streaming.
    """
    try:
        filter_name = (
            req.company_name.strip()
            if req.company_name and req.company_name.strip()
            else None
        )
        output_pdf_path = build_report(company_filter=filter_name)

        if not os.path.exists(output_pdf_path):
            raise HTTPException(
                status_code=500, detail="Report generation failed to create PDF file."
            )

        background_tasks.add_task(_cleanup_temp_file, output_pdf_path)
        download_name = clean_download_filename(filter_name)

        return FileResponse(
            path=output_pdf_path,
            filename=download_name,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{download_name}"'},
        )
    except CompanyNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except AmbiguousCompanyError as e:
        return JSONResponse(
            status_code=409,
            content={"detail": str(e), "candidates": e.candidates[:10]},
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to generate Scope 3 report: {str(e)}"
        )
