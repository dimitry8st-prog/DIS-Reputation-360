import asyncio

import httpx

BASE = "http://127.0.0.1:18000"
WORKER = "pilot-worker-token-111"
OPERATOR = "pilot-operator-token-222"


async def main() -> None:
    async with httpx.AsyncClient(base_url=BASE, timeout=30.0) as client:
        created = (
            await client.post(
                "/api/reviews",
                json={
                    "name": "UTF8Клиент",
                    "text": "Спасибо, всё отлично и очень удобно, рекомендую!",
                },
            )
        ).json()
        print("created", created["id"], created["status"])

        review = None
        for _ in range(20):
            await asyncio.sleep(2)
            rows = (await client.get("/api/reviews", headers={"X-Worker-Token": WORKER})).json()
            review = next(item for item in rows if item["id"] == created["id"])
            if review["status"] == "pending" and review.get("response"):
                break
            if review["status"] == "processed":
                raise SystemExit("auto-published unexpectedly")

        assert review is not None
        print("draft", review["status"], review["tone"], review["response"][:60])
        assert review["tone"] == "positive"

        public = (await client.get("/api/reviews")).json()
        assert all(item["id"] != created["id"] for item in public)

        forbidden = await client.patch(
            f"/api/reviews/{created['id']}",
            headers={"X-Worker-Token": WORKER},
            json={"status": "processed", "response": review["response"]},
        )
        print("worker_publish", forbidden.status_code)
        assert forbidden.status_code == 403

        published = await client.patch(
            f"/api/operator/reviews/{created['id']}",
            headers={"X-Operator-Token": OPERATOR},
            json={"status": "processed", "response": review["response"], "claimed": True},
        )
        print("operator_publish", published.status_code, published.json()["status"])

        public2 = (await client.get("/api/reviews")).json()
        item = next(row for row in public2 if row["id"] == created["id"])
        assert item["response"]
        print("UTF8_PATH_OK", item["id"])


if __name__ == "__main__":
    asyncio.run(main())
