from typing import List, Optional

from pydantic import BaseModel, Field


class ConceptData(BaseModel):
    title: str = Field(..., description="The title of the concept")
    description: str = Field(..., description="Detailed description of the concept")
    estimated_duration: str = Field(
        ..., description="Estimated duration (e.g., '7 minutes')"
    )
    learning_objectives: List[str] = Field(
        ..., description="List of learning objectives"
    )
    content_points: Optional[List[str]] = Field(
        default=[], description="Key content points to cover"
    )
    prerequisites: List[str] = Field(
        default_factory=list, description="Prerequisites for this concept"
    )
    next_concepts: List[str] = Field(
        default_factory=list, description="Suggested next concepts"
    )
    tags: Optional[List[str]] = Field(default=[], description="Concept tags")
    bloom_level: Optional[str] = Field(
        default="B2 - Understand", description="Bloom's taxonomy level"
    )
    difficulty: Optional[str] = Field(
        default="L1 - Beginner", description="Difficulty level"
    )
    domain: Optional[str] = Field(
        default="",
        description="Domain string (e.g., 'Mathematics › Algebra › Foundational › Theory')",
    )


class LatexInput(BaseModel):
    course_id: str = Field(..., description="Course identifier")
    concept_id: str = Field(
        ..., description="Concept identifier (e.g., 'MA-LA-FN-TH-000001')"
    )
    concept_data: ConceptData = Field(
        ..., description="The concept data to generate LaTeX from"
    )
    actor_id: str
    regeneration: Optional[bool] = Field(default=False, description="Flag indicating if this is a regeneration attempt")
    feedback: Optional[str] = Field(default=None, description="Human-in-the-loop feedback to incorporate in regeneration")


class LatexGenerationResponse(BaseModel):
    tex_gcs_path: str = Field(..., description="GCS path to the generated .tex file")
    pdf_gcs_path: str = Field(..., description="GCS path to the compiled .pdf file")
