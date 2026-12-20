import os
import sys
import uvicorn
from app.config import settings

if __name__ == "__main__":
    target=sys.argv[1] if len(sys.argv)>1 else "api"
    if target=="api":
        uvicorn.run("app.api.main:app",host=settings.api_host,port=settings.api_port,reload=False)
    elif target=="ui":
        import streamlit.web.cli as stcli
        sys.argv=["streamlit","run","app/ui/dashboard.py","--server.address","127.0.0.1"]
        sys.exit(stcli.main())
    else:
        raise SystemExit("Usage: python run.py [api|ui]")
