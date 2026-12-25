"""Handle one local inference request, then exit. No external client needed."""

from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer

from .model import predict


class InferenceHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/predict":
            self.send_error(404)
            return
        x, weight = 4.0, 2.625
        result = predict(x, weight)
        body = f'{{"prediction": {result}}}'.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 0), InferenceHandler) as server:
        client = HTTPConnection(*server.server_address)
        try:
            # Queue the request before handling it, so stepping needs no timer or worker.
            client.request("GET", "/predict")
            server.handle_request()
            print(client.getresponse().read().decode())
        finally:
            client.close()
