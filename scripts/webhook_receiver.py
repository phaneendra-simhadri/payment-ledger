"""A minimal webhook receiver: the other side of the outbox, as a merchant would build it.

    python -m scripts.webhook_receiver        (listens on :9000, POST /webhooks)

It shows the three things every receiver must do:
  1. verify the signature over the raw body (reject forged or modified events),
  2. reject stale timestamps (reject captured events replayed later),
  3. dedupe on the event id, because delivery is at-least-once.
"""

from __future__ import annotations

import os

import uvicorn
from fastapi import FastAPI, HTTPException, Request

from app.services.webhooks import EVENT_ID_HEADER, SIGNATURE_HEADER, verify

SECRET = os.environ.get('WEBHOOK_SECRET', 'dev-only-insecure-secret-change-me')

app = FastAPI(title='Example webhook receiver')
seen_event_ids: set[str] = set()  # a real receiver keeps this in its database


@app.post('/webhooks')
async def receive(request: Request) -> dict[str, str]:
    body = (await request.body()).decode()
    if not verify(SECRET, request.headers.get(SIGNATURE_HEADER, ''), body):
        raise HTTPException(400, 'invalid signature')

    event_id = request.headers.get(EVENT_ID_HEADER, '')
    if event_id in seen_event_ids:
        return {'status': 'duplicate ignored'}  # still answer 2xx, so the sender stops retrying
    seen_event_ids.add(event_id)

    print(f'event {event_id}: {body}', flush=True)
    return {'status': 'processed'}


if __name__ == '__main__':
    uvicorn.run(app, host='0.0.0.0', port=int(os.environ.get('PORT', '9000')))  # noqa: S104
