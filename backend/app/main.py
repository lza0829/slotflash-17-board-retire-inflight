from __future__ import annotations
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from app.config import PROJECT_NAME
from app.routers import align, boards, boot, firmwares, orders, policy, settings, slots
from app.seed import seed_if_empty
from app.services.decommission import DecommissionError

seed_if_empty()

app = FastAPI(title=PROJECT_NAME)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
for mod in (firmwares, boards, slots, orders, boot, policy, align, settings):
    app.include_router(mod.router, prefix="/api")


@app.exception_handler(DecommissionError)
async def _decommission_error(_: Request, exc: DecommissionError):
    # tx() 已把整笔回滚：板仍在册、缺口桶无行、在途单仍「写闪中」。
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.get("/api/健康")
def health_check():
    return {"产品": PROJECT_NAME, "状态": "正常"}
