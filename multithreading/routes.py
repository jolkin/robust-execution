from fastapi import APIRouter, Request
import time
from .locked_data import LockedData

router = APIRouter()
data = LockedData()

@router.post("/add")
async def add(request: Request):
    print(f"hit add with data: {data}")
    data.add(2)

@router.post("/multiply")
async def multiply(request: Request):
    print("hit multiply")
    data.multiply(3)

@router.post("/add-slow")
async def add_slow(request: Request):
    print("hit slow add")
    data.add(2, True)