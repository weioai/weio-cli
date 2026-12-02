"""Credential-free fixture for public discovery and session-required v1 reads."""

import argparse
import json
from http.server import BaseHTTPRequestHandler, HTTPServer


FIXTURE_BEARER = "v1-contract-fixture"


def read_response(path, authorization, *, protected_root=False):
    if path == "/v1" and not protected_root:
        return 200, {"tool_calling": True}
    if path not in ("/v1", "/v1/models"):
        return 404, {"error": {"message": "Unknown fixture route"}}
    if authorization != f"Bearer {FIXTURE_BEARER}":
        return 401, {"error": {"message": "Fixture gateway refused the bearer"}}
    if path == "/v1":
        return 200, {"tool_calling": True}
    return 200, {"object": "list", "data": [{"id": "auto"}]}


def make_server(*, protected_root=False):
    """Create a disposable HTTP server bound only to an ephemeral loopback port."""

    class Gateway(BaseHTTPRequestHandler):
        def do_GET(self):
            status, payload = read_response(
                self.path, self.headers.get("Authorization"), protected_root=protected_root,
            )
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return HTTPServer(("127.0.0.1", 0), Gateway)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protected-root", action="store_true",
                        help="Require the fixture bearer for GET /v1 as well as GET /v1/models.")
    args = parser.parse_args()
    with make_server(protected_root=args.protected_root) as server:
        print(f"http://127.0.0.1:{server.server_port}/v1", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
