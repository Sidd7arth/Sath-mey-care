"""ASGI entry point serving the browser home and the existing Caresaar API."""

from pathlib import Path

from caresaar_api.app import create_app
from fastapi.staticfiles import StaticFiles

from caresaar.feature.home import web_view

app = create_app()
app.include_router(web_view.router)
app.mount("/ui", StaticFiles(directory=Path(web_view.__file__).with_name("web_assets")), name="ui")
