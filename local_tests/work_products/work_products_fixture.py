"""기존 로컬 하네스를 사용한 무과금 계약 테스트 경로 설정."""
import os, sys
from pathlib import Path
ROOT=Path(os.environ['LOCAL_HARNESS_ROOT']).resolve()
sys.path[:0]=[str(ROOT),str(ROOT/'engine-template')]
