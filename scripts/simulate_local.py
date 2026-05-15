"""
scripts/simulate_local.py
─────────────────────────
End-to-end local simulation script.

What it does:
1. Produces N fake concept messages to `latex.requested`.
2. Subscribes to `latex.completed` and `latex.dlq` to capture results.
3. Prints a pass/fail report.

Prerequisites (run first):
    docker compose up -d

Usage:
    python scripts/simulate_local.py [--count 3] [--brokers localhost:9092]

TOPICS:
    latex.requested   ← producer sends here
    latex.completed   ← success events arrive here
    latex.dlq         ← permanently-failed messages land here
"""

import argparse
import asyncio
import json
import uuid
from datetime import datetime


async def produce_messages(count: int, brokers: str) -> list[str]:
    """
    Publish `count` fake concept payloads to latex.requested.
    Returns the list of concept_ids that were sent.
    """
    from aiokafka import AIOKafkaProducer

    producer = AIOKafkaProducer(bootstrap_servers=brokers, acks="all")
    await producer.start()

    concept_ids: list[str] = []
    try:
        for i in range(count):
            concept_id = f"sim-concept-{uuid.uuid4().hex[:8]}"
            payload = {
                "concept_id": concept_id,
                "course_id": "sim-course-001",
                "actor_id": "sim-user-001",
                "concept_data": {
                    "title": f"Introduction to Topic {i + 1}",
                    "description": (
                        "A simulated concept for local integration testing. "
                        "This description contains enough text to exercise the LaTeX pipeline."
                    ),
                    "content_points": [
                        f"Key point {j + 1} for topic {i + 1}" for j in range(5)
                    ],
                    "learning_objectives": [
                        "Understand the basic concept",
                        "Apply the concept in practice",
                    ],
                    "domain": "Simulation › Testing",
                    "prerequisites": ["Basic Python", "Basic Math"],
                    "next_concepts": ["Advanced Testing"],
                },
            }

            await producer.send_and_wait(
                topic="latex.requested",
                key=concept_id.encode(),
                value=json.dumps(payload).encode(),
            )
            concept_ids.append(concept_id)
            print(f"  📤 Sent  [{i+1}/{count}]  concept_id={concept_id}")

    finally:
        await producer.stop()

    return concept_ids


async def consume_results(
    expected_ids: list[str], brokers: str, timeout_seconds: int = 120
) -> dict:
    """
    Listen to latex.completed and latex.dlq until all sent concept_ids are
    accounted for (or the timeout expires).

    Returns a dict: {"completed": [...], "dlq": [...], "missing": [...]}
    """
    from aiokafka import AIOKafkaConsumer

    consumer = AIOKafkaConsumer(
        "latex.completed",
        "latex.dlq",
        bootstrap_servers=brokers,
        group_id=f"sim-checker-{uuid.uuid4().hex[:6]}",
        auto_offset_reset="latest",  # we only care about messages produced this run
        enable_auto_commit=True,
    )
    await consumer.start()

    pending = set(expected_ids)
    completed: list[str] = []
    dlq: list[str] = []

    deadline = asyncio.get_event_loop().time() + timeout_seconds
    print(f"\n  🔭 Listening for results (timeout={timeout_seconds}s)…")

    try:
        while pending and asyncio.get_event_loop().time() < deadline:
            try:
                result = await asyncio.wait_for(
                    consumer.getmany(timeout_ms=2000, max_records=20),
                    timeout=5,
                )
                for _tp, messages in result.items():
                    for msg in messages:
                        data = json.loads(msg.value.decode())
                        cid = (
                            data.get("concept_id")
                            or data.get("original_message", {}).get("concept_id")
                        )
                        if cid in pending:
                            pending.discard(cid)
                            if msg.topic == "latex.completed":
                                completed.append(cid)
                                print(f"  ✅ Completed: {cid}")
                            else:
                                dlq.append(cid)
                                print(f"  ❌ DLQ:       {cid}  reason={data.get('error_details', {}).get('error_message', 'unknown')}")
            except asyncio.TimeoutError:
                continue
    finally:
        await consumer.stop()

    return {
        "completed": completed,
        "dlq": dlq,
        "missing": list(pending),
    }


def print_report(sent: list[str], results: dict) -> None:
    print("\n" + "=" * 60)
    print("  LOCAL SIMULATION REPORT")
    print(f"  {datetime.utcnow().isoformat()}Z")
    print("=" * 60)
    print(f"  Sent:      {len(sent)}")
    print(f"  Completed: {len(results['completed'])}  ✅")
    print(f"  DLQ:       {len(results['dlq'])}  ❌")
    print(f"  Missing:   {len(results['missing'])}  ⏳ (timed out)")
    print("=" * 60)

    if results["missing"]:
        print("\n  ⚠️  These concept_ids never produced a result:")
        for cid in results["missing"]:
            print(f"     • {cid}")

    if results["completed"] and not results["dlq"] and not results["missing"]:
        print("\n  🎉 All messages processed successfully!")
    print()


async def main(count: int, brokers: str, timeout: int) -> None:
    print(f"\n🚀 Starting simulation — {count} messages → {brokers}\n")

    # Step 1: Produce
    print("─── PRODUCE ────────────────────────────────────────────")
    concept_ids = await produce_messages(count, brokers)

    # Step 2: Consume results
    print("\n─── CONSUME RESULTS ────────────────────────────────────")
    results = await consume_results(concept_ids, brokers, timeout_seconds=timeout)

    # Step 3: Report
    print_report(concept_ids, results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Local Kafka simulation for latex-content-generator")
    parser.add_argument("--count", type=int, default=3, help="Number of concept messages to send")
    parser.add_argument("--brokers", default="localhost:9092", help="Kafka bootstrap servers")
    parser.add_argument("--timeout", type=int, default=120, help="Seconds to wait for results")
    args = parser.parse_args()

    asyncio.run(main(args.count, args.brokers, args.timeout))
