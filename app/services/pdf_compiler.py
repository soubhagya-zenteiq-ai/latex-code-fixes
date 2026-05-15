"""
# app/services/pdf_compiler.py

This service is the 'Compiler' of the system. It handles the local environment
needed to turn a raw LaTeX string into a finished PDF file.

ROLE:
1. Manages a temporary working directory for each compilation.
2. Injects necessary assets (style files, logos, themes) from 'app/latex_assets/'.
3. Executes 'latexmk -pdf' — automatically determines the number of passes needed.
4. Validates the resulting PDF and uploads both .tex and .pdf to the storage backend
   (MinIO in dev, GCS in prod).

TECHNICAL REQUIREMENTS:
- Requires 'latexmk' (perl + TeX Live) to be installed in the system PATH.
  Install: apt-get install latexmk texlive-latex-base texlive-latex-extra
- Uses 'ahamx-bodhi' style files which must exist in 'app/latex_assets/'.

WHY latexmk INSTEAD OF pdflatex x2:
- Automatically detects if a second (or third) pass is needed by comparing .aux
  file checksums. Beamer slides rarely need more than one pass.
- At 1 million PDFs this halves CPU cost compared to the blind double-pass.

EXAMPLE USAGE:
    compiler = PDFCompilerService(storage_client)
    paths = await compiler.compile_latex_to_pdf(
        concept_id="limits_01",
        latex_content="\\documentclass{beamer}...",
        actor_id="user1",
        course_id="math101"
    )
"""

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, Optional

from lib.utils.logger import logger

from app.infra.clients.storage_client import StorageClient


class PDFCompilerService:
    """
    Service responsible for the low-level compilation of LaTeX source into PDF.
    """

    def __init__(self, storage_client: Optional[StorageClient] = None):
        """
        Initializes the compiler and verifies that the environment is ready.
        """
        self.latex_assets_dir = Path(__file__).parent.parent / "latex_assets"
        self.storage_client = storage_client
        self.compilation_timeout = 30  # seconds (reduced from 60 — alert on long hangs)

        # Verify latexmk is available at startup
        self._verify_latexmk_installed()

    def _verify_latexmk_installed(self):
        """
        Check if 'latexmk' is available in the system PATH.
        Raises RuntimeError if not found, as the service cannot function without it.
        """
        try:
            result = subprocess.run(
                ["latexmk", "--version"], capture_output=True, timeout=5
            )
            if result.returncode == 0:
                logger.info("latexmk is available and ready")
            else:
                logger.warning("latexmk found but returned non-zero exit code")
        except FileNotFoundError:
            logger.error("latexmk not found in PATH. LaTeX compilation will fail.")
            raise RuntimeError(
                "latexmk is not installed. "
                "Run: apt-get install latexmk texlive-latex-base texlive-latex-extra"
            )
        except Exception as e:
            logger.warning(f"Could not verify latexmk installation: {e}")

    async def compile_latex_to_pdf(
        self,
        concept_id: str,
        latex_content: str,
        actor_id: str,
        course_id: str,
    ) -> Dict[str, str]:
        """
        Complete lifecycle of turning LaTeX code into a PDF.
        
        Steps:
        1. Create a temporary folder.
        2. Copy style assets (themes, logos).
        3. Write the .tex file.
        4. Run pdflatex twice.
        5. Upload files to GCS.
        
        Args:
            concept_id: Unique identifier for the concept.
            latex_content: The raw LaTeX source code.
            actor_id: The ID of the user requesting the PDF.
            course_id: The ID of the parent course.

        Returns:
            Dict: Dictionary containing 'tex_gcs_path' and 'pdf_gcs_path'.
        """
        logger.info(f"Compiling LaTeX to PDF for concept: {concept_id}")
        
        # Pre-flight check for common LLM syntax errors
        self._validate_latex_content(latex_content, concept_id)
        
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)

            # Copy LaTeX assets (style files, images, etc.) needed for compilation
            if self.latex_assets_dir.exists():
                logger.info(f"Copying assets from {self.latex_assets_dir}")
                for item in self.latex_assets_dir.iterdir():
                    if item.is_file():
                        shutil.copy2(item, temp_path / item.name)
                    elif item.is_dir():
                        shutil.copytree(item, temp_path / item.name, dirs_exist_ok=True)

            # Write the raw LaTeX content to a file in the temp directory
            tex_filename = f"{concept_id}.tex"
            tex_path = temp_path / tex_filename

            try:
                with open(tex_path, "w", encoding="utf-8") as f:
                    f.write(latex_content)
                logger.info(f"LaTeX file written: {tex_path}")
            except Exception as e:
                logger.error(f"Failed to write LaTeX file: {e}")
                raise RuntimeError(f"Failed to write LaTeX file: {e}")

            # Run latexmk (smart multi-pass, only re-runs if needed)
            pdf_bytes = await self._compile_with_latexmk(
                temp_path, tex_filename, concept_id
            )

            # Upload the results to the storage backend (MinIO or GCS)
            storage_paths = await self._upload_to_storage(
                actor_id=actor_id,
                course_id=course_id,
                concept_id=concept_id,
                pdf_bytes=pdf_bytes,
                latex_content=latex_content,
            )

            return storage_paths

    async def _compile_with_latexmk(
        self, working_dir: Path, tex_filename: str, concept_id: str
    ) -> bytes:
        """
        Runs 'latexmk -pdf' which automatically determines how many pdflatex
        passes are required by inspecting .aux file checksums.

        - 1 pass for most Beamer presentations (no TOC / cross-refs).
        - 2-3 passes only when genuinely needed (TOC, labels, bibliography).

        This replaces the old blind double-pass approach.

        Returns:
            bytes: The binary content of the generated PDF.
        """
        logger.info(f"Running latexmk on {tex_filename}")

        try:
            result = subprocess.run(
                [
                    "latexmk",
                    "-pdf",              # produce PDF via pdflatex
                    "-interaction=nonstopmode",
                    "-halt-on-error",
                    "-file-line-error",
                    tex_filename,
                ],
                cwd=working_dir,
                capture_output=True,
                text=True,
                timeout=self.compilation_timeout,
            )

            if result.returncode != 0:
                logger.error(f"latexmk failed:\n{result.stdout[-800:]}")
                raise RuntimeError(
                    f"LaTeX compilation failed: {result.stderr or result.stdout[-300:]}"
                )

            # Verify PDF exists and is non-empty
            pdf_path = working_dir / f"{concept_id}.pdf"
            if not pdf_path.exists():
                raise RuntimeError("PDF file was not generated despite successful exit code.")

            with open(pdf_path, "rb") as f:
                pdf_bytes = f.read()

            if len(pdf_bytes) == 0:
                raise RuntimeError("latexmk produced an empty PDF (0 bytes) — possible font/encoding error.")

            logger.info(f"PDF compiled successfully via latexmk. Size: {len(pdf_bytes)} bytes")
            return pdf_bytes

        except subprocess.TimeoutExpired:
            logger.error(f"latexmk timed out after {self.compilation_timeout}s")
            raise RuntimeError(
                f"LaTeX compilation timed out after {self.compilation_timeout}s. "
                "Possible infinite loop or malformed document."
            )
        except Exception as e:
            logger.error(f"Unexpected error during LaTeX compilation: {e}")
            raise RuntimeError(f"LaTeX compilation failed: {str(e)}")

    async def _upload_to_storage(
        self,
        actor_id: str,
        course_id: str,
        concept_id: str,
        pdf_bytes: bytes,
        latex_content: str,
    ) -> Dict[str, str]:
        """
        Uploads both the source .tex and the result .pdf to the active storage backend.
        In development: MinIO.  In production: GCS.
        The path structure follows: {actor_id}/{course_id}/concepts/{concept_id}/...
        """
        logger.info(f"Uploading files to storage for concept: {concept_id}")

        base_path = f"{actor_id}/{course_id}/concepts/{concept_id}"
        tex_blob_name = f"{base_path}/{concept_id}.tex"
        pdf_blob_name = f"{base_path}/{concept_id}.pdf"

        try:
            # Upload the source LaTeX string
            tex_path = await self.storage_client.upload_from_string(
                content=latex_content,
                destination_blob_name=tex_blob_name,
                content_type="application/x-tex",
            )
            
            # Upload the binary PDF bytes
            pdf_path = await self.storage_client.upload_from_string(
                content=pdf_bytes,
                destination_blob_name=pdf_blob_name,
                content_type="application/pdf",
            )

            return {"tex_gcs_path": tex_path, "pdf_gcs_path": pdf_path}
        except Exception as e:
            logger.error(f"Failed to upload files to storage: {e}")
            raise RuntimeError(f"Storage upload failed: {str(e)}")

    def _validate_latex_content(self, latex_content: str, concept_id: str) -> None:
        """
        Performs a 'pre-flight' validation to catch obvious AI mistakes.
        Specifically looks for empty mandatory commands like \titleframe{}.
        """
        import re

        # Look for \titleframe{ } with nothing inside - a common LLM mistake
        titleframe_pattern = r"\\titleframe\{\s*\}"
        if re.search(titleframe_pattern, latex_content):
            logger.error(f"Found empty titleframe argument in {concept_id}")
            raise ValueError("LaTeX content contains empty \titleframe argument.")

        logger.info("LaTeX content validation passed")

