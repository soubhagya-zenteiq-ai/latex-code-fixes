from fastapi import APIRouter, Depends, HTTPException, status
from lib.utils.logger import logger

from app.core.deps import get_storage, get_openai
from app.infra.clients.openai_client import OpenAIClient
from app.infra.clients.storage_client import StorageClient
from app.schemas.latex import LatexGenerationResponse, LatexInput
from app.services.latex_generator import LatexGeneratorService

router = APIRouter()


@router.post("/generate", response_model=LatexGenerationResponse)
async def create_latex_content(
    latex_input: LatexInput,
    openai_client: OpenAIClient = Depends(get_openai),
    storage_client: StorageClient = Depends(get_storage),
):
    """
    Generate LaTeX Beamer presentation files from concept data

    Args:
        latex_input: Input containing course_id, concept_id, and concept_data
        openai_client: OpenAI client dependency
        gcs_client: GCS client dependency

    Returns:
        LatexGenerationResponse with GCS paths to generated files
    """
    try:
        logger.info(f"Generating LaTeX for concept: {latex_input.concept_id}")

        # Initialize the LaTeX generator service
        generator = LatexGeneratorService(openai_client, storage_client=storage_client)

        # Generate LaTeX content - returns dict with tex_gcs_path and pdf_gcs_path
        gcs_paths = await generator.generate_latex(
            concept_id=latex_input.concept_id,
            course_id=latex_input.course_id,
            actor_id=latex_input.actor_id,
            concept_data=latex_input.concept_data,
            temperature=0.3,
            max_tokens=16000,
        )

        return LatexGenerationResponse(**gcs_paths)

    except Exception as e:
        logger.error(f"Error generating LaTeX content: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to generate LaTeX content: {str(e)}",
        )
