import os
import shutil
import secrets
import threading
from typing import List
from contextlib import contextmanager

from fastapi import FastAPI, Depends, HTTPException, status, UploadFile, File
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.responses import StreamingResponse, HTMLResponse
from pydantic import BaseModel
from dotenv import load_dotenv

load_dotenv()

app = FastAPI()

USER1 = os.getenv("USER1")
USER1_PASSWORD = os.getenv("USER1_PASSWORD")
USER2 = os.getenv("USER2")
USER2_PASSWORD = os.getenv("USER2_PASSWORD")
PORT = int(os.getenv("PORT", 8000))

USERS = {}
if USER1 and USER1_PASSWORD:
    USERS[USER1] = {"password": USER1_PASSWORD, "root": "/mnt/hdd1"}
if USER2 and USER2_PASSWORD:
    USERS[USER2] = {"password": USER2_PASSWORD, "root": "/mnt/hdd2"}

if not USER1 or not USER1_PASSWORD or not USER2 or not USER2_PASSWORD or not PORT:
    raise ValueError("not USER1, USER1_PASSWORD, USER2, USER2_PASSWORD, PORT")

for user_conf in USERS.values():
    try:
        os.makedirs(user_conf["root"], exist_ok=True)
    except OSError:
        pass

security = HTTPBasic()

class FileLockManager:
    def __init__(self):
        self._locks = {}
        self._meta_lock = threading.Lock()

    @contextmanager
    def acquire(self, path: str):
        with self._meta_lock:
            if path not in self._locks:
                self._locks[path] = threading.Lock()
            lock = self._locks[path]
        
        lock.acquire()
        try:
            yield
        finally:
            lock.release()

    @contextmanager
    def acquire_two(self, path1: str, path2: str):
        p1, p2 = sorted([path1, path2])
        if p1 == p2:
            with self.acquire(p1):
                yield
        else:
            with self.acquire(p1):
                with self.acquire(p2):
                    yield

lock_manager = FileLockManager()

def get_current_username(credentials: HTTPBasicCredentials = Depends(security)):
    if credentials.username not in USERS:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Basic"},
        )

    user_info = USERS[credentials.username]
    if not secrets.compare_digest(credentials.password, user_info["password"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username

class RenameRequest(BaseModel):
    new_name: str

def get_user_root(username: str):
    return USERS[username]["root"]

def get_file_path(filename: str, username: str):
    root = get_user_root(username)
    safe_filename = os.path.basename(filename)
    return os.path.join(root, safe_filename)

def file_iterator(file_path: str, chunk_size: int = 1024 * 1024):
    with lock_manager.acquire(file_path):
        if not os.path.exists(file_path):
            return
        with open(file_path, "rb") as f:
            while chunk := f.read(chunk_size):
                yield chunk

@app.get("/", response_class=HTMLResponse)
def read_root():
    with open("index.html", "r", encoding="utf-8") as f:
        return f.read()

@app.get("/files", response_model=List[str])
def list_files(username: str = Depends(get_current_username)):
    root = get_user_root(username)
    
    if not os.path.exists(root):
        raise HTTPException(status_code=500, detail="User storage directory not found")

    try:
        files = os.listdir(root)
    except PermissionError:
         raise HTTPException(status_code=500, detail="Permission denied")
         
    return files

@app.post("/files/upload")
def upload_file(file: UploadFile = File(...), username: str = Depends(get_current_username)):
    file_path = get_file_path(file.filename, username)
    
    try:
        with lock_manager.acquire(file_path):
            with open(file_path, "wb") as buffer:
                shutil.copyfileobj(file.file, buffer)
    except PermissionError:
        raise HTTPException(status_code=500, detail="Permission denied to write file")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Upload failed: {str(e)}")
        
    return {"message": "File uploaded successfully", "filename": file.filename}

@app.get("/files/download/{filename}")
def download_file(filename: str, username: str = Depends(get_current_username)):
    file_path = get_file_path(filename, username)
    
    if not os.path.exists(file_path):
        raise HTTPException(status_code=404, detail="File not found")
        
    return StreamingResponse(
        file_iterator(file_path), 
        media_type='application/octet-stream',
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )

@app.delete("/files/delete/{filename}")
def delete_file(filename: str, username: str = Depends(get_current_username)):
    file_path = get_file_path(filename, username)
    
    with lock_manager.acquire(file_path):
        if not os.path.exists(file_path):
            raise HTTPException(status_code=404, detail="File not found")
        
        try:
            os.remove(file_path)
        except PermissionError:
            raise HTTPException(status_code=500, detail="Permission denied to delete file")
        
    return {"message": f"File '{filename}' deleted successfully"}

@app.put("/files/rename/{filename}")
def rename_file(filename: str, request: RenameRequest, username: str = Depends(get_current_username)):
    old_path = get_file_path(filename, username)
    new_path = get_file_path(request.new_name, username)
    
    with lock_manager.acquire_two(old_path, new_path):
        if not os.path.exists(old_path):
            raise HTTPException(status_code=404, detail="File not found")
            
        if os.path.exists(new_path):
            raise HTTPException(status_code=400, detail="A file with the new name already exists")
        
        try:
            os.rename(old_path, new_path)
        except PermissionError:
            raise HTTPException(status_code=500, detail="Permission denied to rename file")

    return {"message": f"File renamed from '{filename}' to '{request.new_name}'"}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)