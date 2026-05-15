import os


# ---- Required environment variables for tests ----
os.environ.setdefault("GCP_PROJECT_ID", "test-project")
os.environ.setdefault("GCP_CONFIGURATION", "test-config")

os.environ.setdefault("GCP_BUCKET_NAME", "test-bucket")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key")

os.environ.setdefault("ENVIRONMENT_LOCAL", "true")
# `staging` is accepted by both local app config and shared `lib` settings.
os.environ.setdefault("ENVIRONMENT", "staging")
