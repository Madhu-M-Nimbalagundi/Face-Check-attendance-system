"""Launch the ordinary local workspace with a single worker."""
import argparse,socket,threading,time,urllib.request,webbrowser
import cv2
import uvicorn

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--port",type=int,default=8000)
    parser.add_argument("--no-browser",action="store_true")
    args=parser.parse_args()
    if not hasattr(cv2,"face"):parser.error("OpenCV contrib is required. Install requirements.txt.")
    try:
        with socket.socket() as check:check.bind(("127.0.0.1",args.port))
    except OSError:parser.error("Port already in use. Stop the other instance or choose another port.")
    url=f"http://127.0.0.1:{args.port}"
    if not args.no_browser:
        def open_when_ready():
            for _ in range(80):
                try:
                    with urllib.request.urlopen(url+"/api/health",timeout=1):pass
                    webbrowser.open(url)
                    return
                except OSError:time.sleep(.25)
        threading.Thread(target=open_when_ready,daemon=True).start()
    uvicorn.run("app.main:app",host="127.0.0.1",port=args.port,workers=1)

if __name__=="__main__":main()
