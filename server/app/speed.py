"""Answers the page already has are not sent again.

The chat page asks for the list of chats every 20 seconds in every open tab. The list carries a tag made from its own
content; a page that sends that tag back (If-None-Match) while nothing has changed gets "304 Not Modified" and no body.
The tag says nothing about any other account: it is made from this account's list only.
"""
import hashlib
import json


def send_json_tagged(handler, obj):
    data = json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8", "replace")
    tag = '"' + hashlib.sha256(data).hexdigest()[:32] + '"'
    asked = [t.strip() for t in (handler.headers.get("If-None-Match") or "").split(",")]
    if tag in asked:
        handler.send_response(304)
        handler.send_header("ETag", tag)
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        return None
    return handler.send_bytes(200, data, "application/json; charset=utf-8", {"ETag": tag, "Cache-Control": "no-store"})
