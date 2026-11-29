<div align="center">

# LG NAS Drive (NC5 / N2R5DD2)

**구형 LG NAS를 Windows 10/11 탐색기에서 일반 디스크처럼 쾌적하게 되살리는 전용 가상 드라이브 앱**

[![Developer](https://img.shields.io/badge/Developer-Lebi%20(@cybereun)-A50034?style=for-the-badge&logo=github&logoColor=white)](https://github.com/cybereun)
[![Release](https://img.shields.io/github/v/release/cybereun/lg-nas-drive?style=for-the-badge&color=059669&label=Release)](https://github.com/cybereun/lg-nas-drive/releases)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011%20(x64)-0078D6?style=for-the-badge&logo=windows&logoColor=white)](#설치-방법)
[![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white)](#개발에-사용된-기술-스택)
[![PySide6](https://img.shields.io/badge/UI-PySide6%20(Qt6)-41CD52?style=for-the-badge&logo=qt&logoColor=white)](#개발에-사용된-기술-스택)
[![License](https://img.shields.io/badge/License-MIT-334155?style=for-the-badge)](LICENSE)

</div>

---

## 👨‍💻 개발자 정보

| 항목 | 내용 |
| :--- | :--- |
| **개발자** | **Lebi** ([@cybereun](https://github.com/cybereun)) |
| **GitHub** | [https://github.com/cybereun](https://github.com/cybereun) |
| **저장소** | [https://github.com/cybereun/lg-nas-drive](https://github.com/cybereun/lg-nas-drive) |
| **릴리즈 다운로드** | [Releases 페이지 바로가기](https://github.com/cybereun/lg-nas-drive/releases/latest) |
| **라이선스** | MIT License |

---

## 💡 이것을 만든 이유

오래전 구매해 두었던 구형 **LG NAS (NC5 / N2R5DD2)**의 하드웨어는 여전히 멀쩡하게 동작하지만, 최신 **Windows 10/11** 환경에서 다시 연결하려고 하면 두 가지 큰 벽에 부딪히게 됩니다.

1. **구형 전용 앱의 한계**: 제조사가 10년 이상 전에 배포한 원격 탐색기(`RemoteNetworkDrive`)는 최신 윈도우에서 정상 동작하지 않거나 연결이 잦게 끊기고, 사용성이 매우 불편합니다.
2. **Windows SMB 1.0 기본 차단**: 구형 LG NAS는 보안에 취약한 **SMB 1.0 (`NT LM 0.12`)**만 지원하기 때문에, 포맷 직후의 Windows 10/11 탐색기에서는 기본 네트워크 드라이브 연결이 차단됩니다.

보안에 취약한 SMB 1.0을 억지로 활성화하지 않고도, **설치 한 번으로 윈도우 탐색기(내 PC)에 일반 드라이브처럼 바로 마운트되어 복사·이동·삭제·이름 변경·문서 직접 편집까지 쾌적하게 사용할 수 있는 현대적인 전용 앱**을 만들기 위해 이 프로젝트를 개발했습니다.

---

## 🛠️ 개발 과정

구형 NAS의 실제 통신 특성과 최신 Windows 11의 파일시스템 제약을 단계별로 분석하여 설계했습니다.

### 1. 프로토콜 및 호환성 정밀 진단
실제 LG NAS NC5 장비의 응답 프로토콜을 분석한 결과 다음 특성을 확인했습니다.
- **SMB (TCP 445)**: 구형 SMB 1.0만 응답 → 최신 Windows 기본 연결 불가.
- **FTP (TCP 21 / ProFTPD)**: `UTF-8`(한글 파일명), `MLSD`, `MDTM`, `MFMT`, `REST STREAM`(이어받기/탐색)을 모두 안정적으로 지원. 다만 `AUTH TLS`가 구형 TLS 1.0 기반이므로 최신 클라이언트에서 거부되는 문제가 있어, 내부망 고속 연결 및 외부망 호환을 위해 **UTF-8 일반 FTP + PASV 모드**를 기본 프로토콜로 채택했습니다.
- **SFTP / SSH (TCP 2020 / OpenSSH 5.5p1)**: 암호화 연결이 필요한 경우를 위해 구형 키 교환(`diffie-hellman-group14-sha1`) 및 암호화(`aes128-ctr`, `hmac-sha1`) 호환 옵션을 자동 주입하도록 구성했습니다.
- **관리자 웹 (TCP 8000)**: 원클릭 브라우저 실행으로 바로 관리 화면에 접근할 수 있도록 통합했습니다.

### 2. 가상 드라이브 마운트 & 구형 HDD 안정화 아키텍처
- **WinFsp 네트워크 드라이브 모드(`--network-mode`) + `rclone` VFS 쓰기 캐시(`--vfs-cache-mode writes`)**:
  - 구형 3.5인치 기계식 HDD가 장착된 NAS에서 로컬 디스크 모드로 마운트하면 Windows 탐색기와 Defender가 대용량 동영상·실행 파일의 썸네일/보안 스캔을 동시 실행해 탐색기 프리징을 유발할 수 있습니다.
  - 이를 방지하기 위해 기본 연결을 **Windows 네트워크 드라이브 모드 + `writes` 캐시 + 작은 읽기 청크(`1M~8M`) + 5분 디렉터리 캐시 + 유휴 소켓 정리(`idle_timeout=30s`)**로 최적화하여, 수 GB 동영상 폴더를 빠르게 넘겨도 탐색기 프리징이나 C: 캐시 폭증 없이 복사·이동·삭제·문서 편집까지 쾌적하게 동작합니다.
- **로컬 RC API 기반 안전 언마운트 & 즉시 새로고침**: Windows GUI 앱(`--windowed`)은 콘솔 시그널(`CTRL_BREAK`) 전달이 불안정할 수 있습니다. 각 마운트 프로세스에 로컬 전용(`127.0.0.1`) ephemeral RC 포트를 부여하고 종료 시 `/core/quit`으로 쓰기 캐시를 안전하게 플러시하며, 트레이·화면의 **폴더 새로고침** 버튼(`/vfs/forget`)으로 디렉터리 목록을 즉시 갱신할 수 있습니다.
- **무평문 자격 증명 보안**: NAS 비밀번호는 **Windows DPAPI(`CryptProtectData`)**로 사용자 계정에 묶어 암호화 저장하며, 마운트 실행 시에도 평문 설정 파일 없이 프로세스 환경변수(`RCLONE_CONFIG=NUL`)와 stdin 난독화(`rclone obscure -`)만 사용합니다.

### 3. 내부망 ↔ 외부망 자동 전환 및 편의 기능 구현
- 15초 주기의 경량 TCP 워치독을 통해 집(내부망 IP)에서는 초고속 로컬 연결을 유지하고, 외부로 이동하면 설정한 외부 주소(DDNS/공인 IP)로 **동일한 드라이브 문자 그대로 자동 전환·재연결**되도록 구현했습니다.
- 실제 NAS 공유 폴더를 실시간으로 불러오는 **폴더 브라우저**, **멀티 드라이브 매핑**, **실시간 전체 진단**, **Wake-on-LAN(WOL)**, **시스템 트레이 상주 및 시작프로그램 자동 실행**을 하나의 PySide6 데스크톱 앱으로 통합했습니다.

### 4. 원클릭 인스톨러 패키징
- 다른 PC에서도 Python이나 드라이버를 따로 설치할 필요 없도록 **PyInstaller**로 독립 실행 파일(`LGNasDrive.exe`)을 빌드하고, **Inno Setup**으로 `rclone.exe` 및 공식 서명된 `WinFsp` 드라이버 설치 파일까지 하나로 묶은 **`LG_NAS_Drive_Setup.exe`**를 제작했습니다.

---

## 🧩 개발에 사용된 기술 스택

| 영역 | 기술 / 도구 | 용도 |
| :--- | :--- | :--- |
| **언어** | Python 3.12 | 앱 핵심 로직, 네트워크 진단, 마운트 제어 |
| **데스크톱 UI** | PySide6 (Qt6) | 모던 Windows 11 스타일 UI, 시스템 트레이, 멀티스레드 작업 |
| **가상 파일시스템** | [WinFsp](https://winfsp.dev/) | Windows 커널 모드 가상 드라이브 드라이버 |
| **VFS 마운트 엔진** | [rclone](https://rclone.org/) | FTP/SFTP 백엔드 연결, VFS 풀 캐시, RC API 제어 |
| **Windows 통합** | `pywin32`, `ctypes` (DPAPI, WinReg, WNet) | 비밀번호 DPAPI 암호화, 시작프로그램 등록, 선택적 SMB 마운트 |
| **아이콘 생성** | Pillow | 멀티 해상도 앱 아이콘(`.ico`) 및 상태별 트레이 아이콘 동적 렌더링 |
| **테스트** | pytest | 암호화, 설정 저장, WOL 패킷, rclone 파라미터 자동화 단위 테스트 |
| **빌드 & 배포** | PyInstaller, Inno Setup | 독립 실행 파일 빌드 및 원클릭 `Setup.exe` 인스톨러 패키징 |

---

## 📦 설치 방법

### 방법 1. 원클릭 설치 파일 사용 (일반 사용자 권장)

1. [Releases 페이지](https://github.com/cybereun/lg-nas-drive/releases/latest)에서 **`LG_NAS_Drive_Setup.exe`**를 다운로드합니다.
2. 다운로드한 설치 파일을 실행하고 안내에 따라 설치를 진행합니다.
   - PC에 가상 드라이브 드라이버(**WinFsp**)가 없는 경우, 설치 과정에서 자동으로 함께 설치됩니다.
   - 설치 옵션에서 **바탕 화면 바로가기** 및 **윈도우 시작 시 자동 실행**을 선택할 수 있습니다.
3. 설치가 완료되면 **LG NAS Drive (NC5)**가 자동으로 실행됩니다.

> 💡 Windows SmartScreen 경고가 표시될 경우(개인 오픈소스 앱 미서명), **[추가 정보] → [실행]**을 클릭하여 진행하시면 됩니다. 모든 소스는 이 저장소에 100% 공개되어 있습니다.

### 방법 2. 소스 코드에서 직접 실행 / 빌드 (개발자용)

```powershell
# 1. 저장소 클론
git clone https://github.com/cybereun/lg-nas-drive.git
cd lg-nas-drive

# 2. 의존성 설치
pip install -r requirements.txt

# 3. 단위 테스트 실행
pytest tests/test_core.py -v

# 4. 앱 실행 (rclone.exe 및 WinFsp 필요)
python main.py

# 5. EXE 및 Setup.exe 인스톨러 직접 빌드 (Inno Setup 필요)
python installer/build_all.py
```

---

## 🚀 사용 방법

### 1단계. 연결 및 계정 설정
1. 앱 실행 후 **[연결 및 계정 설정]** 탭으로 이동합니다.
2. 아래 정보를 입력합니다.
   - **내부 고정 IP**: 공유기에서 NAS에 할당한 내부 IP (예: `192.168.0.100`)
   - **외부 주소 (선택)**: 카페·회사 등 외부에서도 접속하려면 공유기 DDNS 또는 공인 IP 입력 *(내부망에서만 사용 시 비워두세요)*
   - **NAS MAC 주소 (선택)**: WOL 원격 전원 켜기 기능을 사용할 경우 입력 (예: `AA:BB:CC:DD:EE:FF`)
   - **포트 설정**: 기본값 `FTP 21` / `SFTP 2020` / `관리자 웹 8000` (NAS 설정에 맞게 변경 가능)
   - **NAS 아이디 / 비밀번호**: LG NAS 사용자 계정 입력
3. **🔍 연결 및 로그인 테스트** 버튼을 눌러 정상 로그인을 확인한 뒤 **💾 설정 저장**을 클릭합니다.

### 2단계. 탐색기 드라이브 연결 및 멀티 드라이브 추가
1. **[드라이브 관리]** 탭에서 기본 생성된 드라이브의 **연결** 버튼(또는 상단 **▶ 전체 연결**)을 클릭합니다.
2. 연결이 완료되면 윈도우 탐색기(**내 PC**)에 지정한 드라이브 문자가 바로 나타나며, 일반 로컬 디스크처럼 **복사 · 이동 · 삭제 · 이름 변경 · 파일 직접 실행/편집**이 가능합니다.
3. 특정 공유 폴더만 별도 드라이브로 추가하고 싶다면 **+ 새 드라이브 추가**를 누른 뒤 **NAS 폴더 불러오기** 버튼으로 실제 폴더 목록을 선택해 원하는 드라이브 문자(`N:`, `W:`, `Z:` 등)를 지정할 수 있습니다.

### 3단계. 외부 원격 접속(내부망 ↔ 외부망 자동 전환) 설정 팁
외부에서도 동일한 드라이브 문자로 자동 전환해 사용하려면 공유기 포트포워딩에 아래 항목이 열려 있어야 합니다.
- **FTP 제어 포트**: `TCP 21` → NAS 내부 IP `21`
- **FTP 패시브 포트 범위**: NAS FTP 설정에 지정된 패시브 포트 구간 → NAS 내부 IP 동일 구간
- *(선택)* **SFTP 포트**: `TCP 2020` (또는 사용 중인 SSH 포트)
- *(선택)* **관리자 웹 포트**: `TCP 8000`

> 설정 탭에서 **네트워크 선택 방식**을 `자동 전환`으로 두면, 집에서는 내부 IP로 초고속 연결되고 외부 네트워크로 이동 시 자동으로 외부 주소로 재연결됩니다.

### 4단계. 편의 기능 활용
- **자동 업데이트 (GitHub Releases)**: 앱 실행 시 및 주기적으로 GitHub 최신 릴리즈를 확인해 새 버전이 출시되면 자동으로 다운로드·드라이브 안전 해제·업그레이드 설치 후 자동 재실행합니다.
- **시스템 트레이 상주**: 창을 닫아도 트레이에서 드라이브 연결이 유지되며, 트레이 우클릭 메뉴에서 연결된 드라이브를 바로 열거나 전체 연결/해제, 폴더 캐시 새로고침, 관리자 웹 열기, WOL 전원 켜기, 업데이트 확인을 빠르게 실행할 수 있습니다.
- **상태 진단 및 도구 탭**: **🩺 지금 전체 진단 실행** 버튼으로 WinFsp·rclone·내부/외부 포트·FTP 로그인 상태를 한눈에 점검할 수 있으며, 필요 시 로컬 VFS 캐시 정리 및 구형 SMB 1.0 활성화 도우미도 제공합니다.

---

## 🔒 보안 및 개인정보 처리
- 이 앱은 외부 서버로 어떠한 사용자 정보나 로그도 전송하지 않습니다.
- 모든 설정은 로컬 PC의 `%APPDATA%\LGNasDrive\config.json`에만 저장되며, 비밀번호는 **Windows DPAPI**로 암호화됩니다.
- 마운트 시 평문 비밀번호 파일이나 명령줄 인자를 남기지 않습니다.

---

## 📄 라이선스
본 프로젝트는 [MIT License](LICENSE)를 따릅니다. 번들 배포되는 오픈소스 구성요소([rclone](https://rclone.org/) — MIT, [WinFsp](https://winfsp.dev/) — GPLv3 with FLOSS exception)는 각 프로젝트의 라이선스를 따릅니다.
