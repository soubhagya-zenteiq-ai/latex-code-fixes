# LaTeX Content Generation Service

An asynchronous, AI-powered microservice that converts educational concept briefs into professionally compiled PDF slide decks (using LaTeX/Beamer). 

This service operates as a background worker within a larger educational platform. It consumes requests from Apache Kafka, invokes OpenAI GPT models to generate LaTeX code, compiles the code into PDFs using `latexmk`, and stores the artifacts in an S3-compatible object storage (MinIO locally, Google Cloud Storage in production).

## Architecture 

- **Message Broker**: Apache Kafka (replaces Google Cloud Pub/Sub)
- **Object Storage**: MinIO (development) / Google Cloud Storage (production)
- **Database**: MongoDB (Course state)
- **Cache**: Redis (Distributed idempotency & retry counters)
- **Compilation**: `latexmk` (Multi-pass PDF generation via TeX Live)
- **App Framework**: FastAPI + Uvicorn + Python 3.11
- **AI**: OpenAI GPT models (via NVIDIA API)

## Local Infrastructure UIs

When running in Docker, you can access the following management interfaces:

| Service | URL | Credentials | Description |
| :--- | :--- | :--- | :--- |
| **FastAPI Docs** | [http://localhost:9100/docs](http://localhost:9100/docs) | - | Interactive API documentation |
| **Kafka UI** | [http://localhost:8080](http://localhost:8080) | - | Browse topics and messages |
| **MinIO Console** | [http://localhost:9001](http://localhost:9001) | `minioadmin` / `minioadmin` | Browse generated PDFs and TeX files |
| **Mongo Express** | [http://localhost:8081](http://localhost:8081) | `admin` / `admin` | Browse course and concept metadata |

## Getting Started (Docker)

The entire stack is containerized and can be started with a single command.

### 1. Environment Variables
Copy the example environment file and add your NVIDIA/OpenAI API key:
```bash
cp .env.example .env
```
Open `.env` and set `NVIDIA_API_KEY`.

### 2. Run the full stack
```bash
sudo docker compose up -d --build
```
This will start Kafka, MongoDB, Redis, MinIO, all UIs, and the LaTeX Application.

## Kafka Topic Flow

The service uses a robust event-driven pipeline:
1. **`latex.requested`**: Incoming generation requests.
2. **`latex.completed`**: Successful generation events (contains storage paths).
3. **`latex.retry`**: Transient failures (automatic retry up to 3 times).
4. **`latex.dlq`**: Permanent failures (Dead Letter Queue) for manual inspection.

## Commands & Usage

### 1. Trigger Generation (Smoke Test)
You can trigger a generation manually using `curl`. 

**Option A: Basic Request**
```bash
curl -X POST "http://localhost:9100/api/v1/latex/generate" \
     -H "Content-Type: application/json" \
     -d '{
       "course_id": "test-course-101",
       "concept_id": "concept-001",
       "actor_id": "user-123",
       "concept_data": {
         "title": "Quantum Physics",
         "description": "Introduction to qubits.",
         "estimated_duration": "10 min",
         "learning_objectives": ["Understand superposition"]
       }
     }'
```

### 2. Trigger Background Generation (Kafka Pipeline)
To test the asynchronous background worker, push a message directly to the Kafka topic.

**IMPORTANT**: Since the Kafka producer sends every line as a new message, you MUST remove newlines when sending a JSON file:

```bash
# Push short.txt to Kafka
cat short.txt | tr -d '\n' | sudo docker exec -i latex-kafka kafka-console-producer \
  --bootstrap-server localhost:9092 \
  --topic latex.requested

# Push payload.txt to Kafka
cat payload.txt | tr -d '\n' | sudo docker exec -i latex-kafka kafka-console-producer \
  --bootstrap-server localhost:9092 \
  --topic latex.requested
```

### 3. View Logs
To see what the AI and the LaTeX compiler are doing:
```bash
sudo docker logs -f latex-app
```

### 4. Monitor & Inspect Topics
You can inspect the state of the pipeline by reading from the different Kafka topics:

```bash
# See successful generations
sudo docker exec latex-kafka kafka-console-consumer --bootstrap-server localhost:9092 --topic latex.completed --from-beginning

# See messages waiting for retry
sudo docker exec latex-kafka kafka-console-consumer --bootstrap-server localhost:9092 --topic latex.retry --from-beginning

# See permanent failures (Dead Letter Queue)
sudo docker exec latex-kafka kafka-console-consumer --bootstrap-server localhost:9092 --topic latex.dlq --from-beginning
```

### 5. Cleanup
To stop everything and remove containers:
```bash
sudo docker compose down
```

## Development

### Prerequisites (for local development without Docker)
1. **uv**: `pip install uv`
2. **TeX Live**: `sudo apt install texlive-full`
3. **Infrastructure**: You still need to run `docker compose up -d kafka mongodb redis minio`.

### Local Execution
```bash
uv sync
uv run uvicorn app.main:app --reload --port 9100
```