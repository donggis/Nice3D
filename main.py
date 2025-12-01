from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from openai import OpenAI
import os, re, tempfile, subprocess
from fastapi.responses import FileResponse

OPENSCAD_PATH = r"D:\OpenSCAD\openscad.exe"

app = FastAPI()


# ---------- Pydantic 모델 ----------
class Prompt(BaseModel):
    prompt: str


class ScadRequest(BaseModel):
    description: str          # 만들고 싶은 부품 설명
    unit: str = "mm"          # 기본 단위
    thickness: float | None = None  # 옵션: 기본 두께
    note: str | None = None          # 추가 조건(예: 코너 라운딩, 구멍 등)


# ---------- OpenAI 클라이언트 ----------
api_key = os.getenv("OPENAI_API_KEY")
if not api_key:
    print("❌ OPENAI_API_KEY 환경변수가 설정되어 있지 않습니다.")

client = OpenAI(api_key=api_key) if api_key else None


# ---------- 유틸: ```scad ... ``` 블록만 추출 ----------
def extract_scad(text: str) -> str:
    m = re.search(r"```scad\s*(.*?)```", text, re.S)
    if m:
        return m.group(1).strip()
    return text.strip()


# ---------- 라우트들 ----------
@app.get("/")
def root():
    return {"message": "Nice3D API is running!"}


@app.post("/test-ai")
def test_ai(body: Prompt):
    if client is None:
        raise HTTPException(
            status_code=500,
            detail="OPENAI_API_KEY가 설정되어 있지 않습니다."
        )

    try:
        resp = client.responses.create(
            model="gpt-4o-mini",
            input=body.prompt,
        )
        answer = resp.output_text
        return {"input": body.prompt, "answer": answer}

    except Exception as e:
        print("❌ OpenAI API 호출 중 에러:", repr(e))
        raise HTTPException(
            status_code=500,
            detail=f"OpenAI API 호출 중 오류가 발생했습니다: {e}"
        )


@app.post("/generate-scad")
def generate_scad(req: ScadRequest):
    """
    사용자의 부품 설명을 바탕으로 OpenSCAD 코드를 생성하는 엔드포인트.
    아직 STL까지는 만들지 않고, .scad 텍스트만 반환합니다.
    """
    if client is None:
        raise HTTPException(
            status_code=500,
            detail="OPENAI_API_KEY가 설정되어 있지 않습니다."
        )

    # ------ 프롬프트 작성 (트리플쿼트 사용 안 함) ------
    system_prompt = (
        f"너는 3D 프린터용 부품을 설계하는 OpenSCAD 전문가이다.\n\n"
        "사용자 설명을 보고 OpenSCAD 코드만 작성하라.\n\n"
        "[필수 규칙]\n"
        f"1. 모든 치수 단위는 {req.unit} 를 사용한다.\n"
        "2. 3D 프린터로 출력 가능한 솔리드 바디를 만든다.\n"
        "3. 최소 벽 두께는 2.0mm 이상으로 설계한다.\n"
        "4. 원형/호는 $fn=96 을 사용해 매끄럽게 만든다.\n"
        "5. include, use, 외부 라이브러리를 사용하지 않는다.\n"
        "6. 결과는 반드시 아래 형식으로만 출력한다:\n\n"
        "```scad\n"
        "// 여기 전체 OpenSCAD 코드\n"
        "// 파라메트릭 변수를 상단에 정의하고 아래에서 사용한다.\n"
        "...\n"
        "```\n\n"
        "[부품 설명]\n"
        f"- 설명: {req.description}\n"
        f"- 기본 두께(thickness) 요청: {req.thickness}\n"
        f"- 추가 메모(note): {req.note}\n\n"
        "모델은 파라메트릭하게 작성해라. "
        "예를 들어 width, height, depth, hole_d 같은 변수를 사용하고, "
        "맨 위에 매개변수를 정의한 뒤 아래에서 사용하도록 한다."
    )

    try:
        resp = client.responses.create(
            model="gpt-4o-mini",
            input=system_prompt,
        )
        raw = resp.output_text
        scad_code = extract_scad(raw)

        return {
            "description": req.description,
            "unit": req.unit,
            "scad_code": scad_code
        }

    except Exception as e:
        print("❌ OpenSCAD 생성 중 에러:", repr(e))
        raise HTTPException(
            status_code=500,
            detail=f"OpenSCAD 코드 생성 중 오류가 발생했습니다: {e}"
        )
@app.post("/render-scad")
def render_scad(req: ScadRequest):
    """
    1) /generate-scad 로 OpenSCAD 코드 생성
    2) 임시 .scad 파일로 저장
    3) OpenSCAD CLI(OPENSCAD_PATH)로 .stl 렌더링
    4) STL 파일을 다운로드용으로 반환
    """
    if client is None:
        raise HTTPException(
            status_code=500,
            detail="OPENAI_API_KEY가 설정되어 있지 않습니다."
        )

    # 1) 먼저 SCAD 코드 생성 재사용
    try:
        code_resp = generate_scad(req)
        scad_code = code_resp["scad_code"]
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"SCAD 생성 실패: {e}")

    # 2) 임시 SCAD 파일 생성
    with tempfile.NamedTemporaryFile(delete=False, suffix=".scad") as f:
        scad_path = f.name
        f.write(scad_code.encode("utf-8"))

    # 3) STL 출력 경로
    stl_path = scad_path.replace(".scad", ".stl")

    # 4) OpenSCAD CLI 실행 (전체 경로 사용)
    try:
        subprocess.run(
            [OPENSCAD_PATH, "-o", stl_path, scad_path],
            check=True
        )
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"OpenSCAD 렌더링 실패: {e}"
        )

    # 5) STL 파일을 응답으로 전송
    return FileResponse(
        stl_path,
        media_type="application/vnd.ms-pki.stl",
        filename="model.stl"
    )
