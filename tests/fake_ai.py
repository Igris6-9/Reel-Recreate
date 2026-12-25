"""A stand-in OpenAI-compatible service for testing the app without a key. It does not read pictures."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def start(texts, size, column="A", port=0):
    """texts: rows with text, start, end, box in pixels, blend. size: upright picture size."""
    w, h = size
    seen = []

    def box(b):
        return {"left": b[0] * 1000 // w, "top": b[1] * 1000 // h, "right": b[2] * 1000 // w, "bottom": b[3] * 1000 // h}

    def answer(body):
        schema = body["response_format"]["json_schema"]["schema"]["properties"]
        if "column" in schema:
            return {"column": column}
        if "boxes" in schema:
            return {"boxes": []}
        return {"effects": [{"first_frame": 2, "last_frame": 3, "description": "White flash"}], "text": [
            {"words": t["text"], "first_frame": t["start"] + 1, "last_frame": t["end"] - 2, "box": box(t["box"]), "color": "#FFFFFF", "moves": False,
             "inverts_background": t.get("blend") == "difference", "font_name": "Helvetica Neue Bold", "font_kind": "helvetica-bold"} for t in texts]}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, value):
            b = json.dumps(value).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def ok(self):
            if self.headers.get("Authorization") == "Bearer good-key":
                return True
            self.reply(401, {"error": {"message": "bad key"}})

        def do_GET(self):
            if self.ok():
                self.reply(200, {"object": "list", "data": [{"id": "fake-vision", "object": "model", "created": 1, "owned_by": "test"}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.ok():
                seen.append(body)
                self.reply(200, {"id": "1", "object": "chat.completion", "created": 1, "model": "fake-vision", "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                                 "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "Here it is:\n```json\n" + json.dumps(answer(body)) + "\n```"}}]})

    server = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/v1", seen
