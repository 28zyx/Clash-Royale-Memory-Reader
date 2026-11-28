import asyncio
from config import HOST, PORT
from server import ControlServer

if __name__ == "__main__":
    srv = ControlServer(host=HOST, port=PORT)
    print(f"Open http://{HOST}:{PORT} in your browser and press START.")
    asyncio.run(srv.start_async())
