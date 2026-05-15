"""
# app/services/latex_generator.py

This service is the 'Writer' of the system. It takes structured concept data and 
uses OpenAI's LLMs to generate professional LaTeX Beamer presentation code.

ROLE:
1. Constructs high-quality, constraint-heavy prompts for the LLM.
2. Calls the OpenAI Chat Completion API.
3. Cleans and extracts raw LaTeX from the LLM response (handling markdown blocks).
4. Hands over the generated LaTeX to the PDFCompilerService for compilation.

EXAMPLE WORKFLOW:
    generator = LatexGeneratorService(openai_client, gcs_client)
    paths = await generator.generate_latex(concept_id="001", concept_data=data, ...)
    # returns {"tex_gcs_path": "...", "pdf_gcs_path": "..."}
"""

from pathlib import Path
from typing import Dict

from lib.utils.logger import logger
from lib.utils.logger import logger as log

from app.core.config import settings
from app.infra.clients.storage_client import StorageClient
from app.infra.clients.openai_client import OpenAIClient
from app.schemas.latex import ConceptData
from app.services.pdf_compiler import PDFCompilerService


class LatexGeneratorService:
    """
    Service responsible for orchestrating the AI-driven LaTeX generation process.
    """

    def __init__(self, openai_client: OpenAIClient, storage_client: StorageClient):
        """
        Initializes the generator with OpenAI and Storage clients.
        Loads the system prompts from the local file system.
        """
        self.openai_client = openai_client
        self.storage_client = storage_client
        self.latex_prompt = self.load_latex_prompt()
        self.system_prompt = self._build_system_prompt()
        self.pdf_compiler = PDFCompilerService(storage_client=storage_client)

    def load_latex_prompt(self) -> str:
        """
        Loads the base instructions from 'app/prompts/base_latex_prompt.md'.
        This file contains the core stylistic and structural rules for the AI.
        
        Returns:
            str: The raw prompt text or a fallback if the file is missing.
        """
        prompt_path = Path(__file__).parent.parent / "prompts" / "base_latex_prompt.md"

        if not prompt_path.exists():
            log.warning(
                f"Blueprint prompt file not found at {prompt_path}, using fallback"
            )
            return """You are an expert curriculum architect specialized in generating structured educational content.
    Generate a comprehensive course structure in JSON format following the provided schema."""

        with open(prompt_path, "r", encoding="utf-8") as f:
            return f.read()

    def _build_system_prompt(self) -> str:
        """
        Wraps the loaded instructions into a final system prompt.
        """
        base_prompt = self.latex_prompt
        return base_prompt

    def _build_user_prompt(self, concept_id: str, concept_data: ConceptData, regeneration: bool = False, feedback: str | None = None) -> str:
        """
        Constructs the specific prompt for a single concept.
        This includes the concept metadata and a list of strict LaTeX rules 
        designed to prevent compilation errors (e.g., handling subtitles, 
        special characters, and proper package usage).
        
        Example Input:
            concept_data.title = "Limits"
            concept_data.domain = "Math > Calculus"
            
        Returns:
            str: A multi-line string prompt ready for the LLM.
        """
        prerequisites_str = (
            ", ".join(concept_data.prerequisites)
            if concept_data.prerequisites
            else "None"
        )
        next_concepts_str = (
            ", ".join(concept_data.next_concepts)
            if concept_data.next_concepts
            else "None"
        )
        domain_parts = (
            concept_data.domain.split(" › ") if concept_data.domain else ["General"]
        )
        domain_hierarchy = " $\\triangleright$ ".join(domain_parts)

        feedback_section = ""
        if regeneration and feedback:
            feedback_section = f"""
        ⚠️ PREVIOUS GENERATION FEEDBACK (CRITICAL) ⚠️
        This is a REGENERATION attempt because the previous output was rejected. 
        You MUST address the following feedback from the reviewer:
        "{feedback}"
        """

        description_str = concept_data.description
        learning_objectives_str = "\\n        - ".join(concept_data.learning_objectives) if concept_data.learning_objectives else "None"
        content_points_str = "\\n        - ".join(concept_data.content_points) if concept_data.content_points else "None"

        user_prompt = f"""
        Generate LaTeX Beamer presentation based *only* on the following brief:
        {feedback_section}
        --- BEGIN CONCEPT BRIEF ---
        Title: {concept_data.title}
        Description: {description_str}
        Domain: {concept_data.domain}
        Duration: {concept_data.estimated_duration}
        Bloom Level: {concept_data.bloom_level}
        Difficulty: {concept_data.difficulty}
        Learning Objectives:
        - {learning_objectives_str}
        Key Content Points:
        - {content_points_str}
        Prerequisites: {prerequisites_str}
        Next Concepts: {next_concepts_str}
        --- END CONCEPT BRIEF ---

        CRITICAL LATEX COMPILATION RULES FOR PDFLATEX:
        
        ⚠️ SUBTITLE HANDLING - MOST IMPORTANT ⚠️
        - DO NOT use \\subtitle command at all - it causes compilation errors with complex formatting
        - Instead, create a "Course Information" frame as the THIRD slide (after title slides)
        - This frame should display the domain hierarchy and prerequisites/next concepts
        - Use this exact structure for the Course Information frame:
        
        \\begin{{frame}}{{Course Information}}
        \\begin{{center}}
        {{\\color{{zenAccent!60!black}}\\textbf{{{domain_hierarchy}}}}}
        
        \\vspace{{0.3cm}}
        
        {{\\footnotesize \\textbf{{Prerequisites:}} {prerequisites_str}}}
        
        {{\\footnotesize \\textbf{{Next Concepts:}} {next_concepts_str}}}
        \\end{{center}}
        \\end{{frame}}
        
        ⚠️ SPECIAL CHARACTERS ⚠️
        - Replace › with $\\triangleright$ in domain hierarchies
        - Use standard LaTeX commands, avoid Unicode special characters
        
        ⚠️ DOUBLE BACKSLASH USAGE ⚠️
        - NEVER use \\\\ in \\titleframe or regular text
        - Use \\par for paragraph breaks in titleframe commands
        - Only use \\\\ inside: tabular, matrix (bmatrix/pmatrix), align/gather environments
        - Before outputting, scan your entire LaTeX for \\\\ and verify each one is valid
        
        ⚠️ PACKAGE USAGE ⚠️
        - Use ahamx-bodhi package
        - The document should start with:
          \\documentclass[aspectratio=169]{{beamer}}
          \\usepackage{{ahamx-bodhi}}
          \\usepackage{{amsmath}}
          \\usepackage{{amssymb}}
          \\usepackage{{listings}}
        
        DOCUMENT STRUCTURE:
        1. First slide: \\titleframe{{AhamX-Bodhi}}{{Where I Becomes Infinite}}
        2. Second slide: \\titleframe{{{concept_data.title}}}{{Mathematics Foundations}} (or appropriate subtitle)
        3. Third slide: Course Information frame (as shown above)
        4. Fourth slide: Learning Objectives with Session Overview keypoints box
        5. Content slides (expand the brief into 15-20 slides total)
        6. Second-to-last slide: Prerequisites and Next Concepts summary
        7. Last slide: \\titleframe{{Thank You!}}{{\\copyright~2025-2026 Zenteiq Aitech Innovations}}
        
        CRITICAL REMINDERS:
        - Your task is to expand this brief into a full, detailed, 15-20 slide deck.
        - Follow ALL rules from the system prompt.
        - The \\title in preamble should be "{concept_data.title}".
        - DO NOT use \\subtitle command - use Course Information frame instead
        - Use \\par (not \\\\) for line breaks in titleframe commands
        - Use boxes (keypoints, summarybox, alertbox, successbox) for critical definitions and summaries
        - Ensure all content fits neatly on the slides and does not overflow
        - NO compilation errors - validate your LaTeX before output
        - Use \\author{{Zenteiq AI}} and \\date{{\\today}} in preamble

        Generate ONLY the .tex file content. Do not use ---FILE-SEPARATOR--- or FILE: headers.
        Output the raw LaTeX code directly. Before outputing the latex you should strictly check the latex for compilation check. 
        
        FINAL VALIDATION CHECKLIST:
        [ ] Using ahamx-bodhi package
        [ ] No \\subtitle command used
        [ ] Course Information frame created as third slide
        [ ] Domain hierarchy uses $\\triangleright$ not ›
        [ ] Scanned entire output for \\\\
        [ ] Verified each \\\\ is inside tabular/matrix/align only
        [ ] No \\\\ in titleframe or regular text
        [ ] No Unicode special characters
        [ ] LaTeX will compile without errors in pdfLaTeX
        """
        return user_prompt

    async def generate_latex(
        self,
        concept_id: str,
        concept_data: ConceptData,
        actor_id: str,
        course_id: str,
        temperature: float = 0.2,
        max_tokens: int = 8192,
        regeneration: bool = False,
        feedback: str | None = None,
    ) -> Dict[str, str]:
        """
        Main entry point to generate a complete PDF from a concept.
        
        Args:
            concept_id: Unique ID for the concept.
            concept_data: The educational content payload.
            actor_id: User ID who requested the generation.
            course_id: The course this concept belongs to.
            temperature: LLM randomness (0.3 is recommended for technical LaTeX).
            max_tokens: Safety limit for LLM response length.

        Returns:
            Dict: A dictionary containing 'tex_gcs_path' and 'pdf_gcs_path'.
        """
        logger.info(f"Generating LaTeX for concept: {concept_id}")

        try:
            system_prompt = self.system_prompt
            user_prompt = self._build_user_prompt(concept_id, concept_data, regeneration, feedback)
            
            # Use OpenAI in production, fallback to a local sample.tex in local environment
            if not settings.ENVIRONMENT_LOCAL:
                messages = [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ]

                response = await self.openai_client.chat_completion(
                    messages=messages,
                    temperature=temperature,
                    top_p=0.7,
                    max_tokens=max_tokens,
                )

                raw_content = response.choices[0].message.content
                logger.info("LaTeX content generated successfully")
            else:
                # Local development mode uses a static sample to save API costs
                sample_tex_path = (
                    Path(__file__).parent.parent / "prompts" / "sample.tex"
                )

                if not sample_tex_path.exists():
                    raise FileNotFoundError(
                        f"sample.tex not found at {sample_tex_path}"
                    )

                with open(sample_tex_path, "r", encoding="utf-8") as f:
                    raw_content = f.read()

                logger.info("LaTeX content loaded from sample.tex successfully")
            
            # Clean up potential markdown formatting from the AI's response
            latex_content = self._extract_latex_content(raw_content)

            # Pass the raw string to the compiler service
            gcs_paths = await self.pdf_compiler.compile_latex_to_pdf(
                concept_id=concept_id,
                latex_content=latex_content,
                actor_id=actor_id,
                course_id=course_id,
            )

            logger.info("LaTeX generated, compiled and uploaded to storage")
            return gcs_paths

        except Exception as e:
            logger.error(f"Error generating LaTeX: {e}")
            raise

    def _extract_latex_content(self, raw_response: str) -> str:
        """
        AI responses often come wrapped in ```latex ... ``` blocks.
        This method strips those blocks and returns the raw .tex string.
        
        Example Input: "Sure! ```latex \documentclass{beamer} ... ```"
        Example Output: "\documentclass{beamer} ..."
        """
        content = raw_response.strip()
        if content.startswith("```latex") or content.startswith("```"):
            content = content.split("```", 1)[1]
            if content.startswith("latex"):
                content = content[5:].strip()
            content = content.rsplit("```", 1)[0].strip()

        # Final sanity check for escaped newlines
        content = content.replace("\\n", "\n")

        return content

