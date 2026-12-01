<div align="center">

# LG NAS Drive (NC5 / N2R5DD2)

**구형 LG NAS를 Windows 10/11 탐색기 가상 드라이브 + 실시간 관리 콘솔(실시간 그래프 · 내장 CD/DVD/BD 시디롬)로 되살리는 전용 데스크톱 앱**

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
| **모바일·태블릿 전용 앱** | [https://github.com/cybereun/lg-nas-mobile](https://github.com/cybereun/lg-nas-mobile) |
| **개인 통합 웹 플랫폼** | [https://github.com/cybereun/lebi-space](https://github.com/cybereun/lebi-space) |
| **릴리즈 다운로드** | [Releases 페이지 바로가기](https://github.com/cybereun/lg-nas-drive/releases/latest) |
| **라이선스** | MIT License |

---

## 💡 이것을 만든 이유

오래전 구매해 두었던 구형 **LG NAS (NC5 / N2R5DD2)**의 하드웨어는 여전히 멀쩡하게 동작하지만, 최신 **Windows 10/11** 환경에서 다시 활용하려고 하면 세 가지 큰 벽에 부딪히게 됩니다.

1. **구형 전용 앱의 한계**: 제조사가 10년 이상 전에 배포한 원격 탐색기(`RemoteNetworkDrive`)는 최신 윈도우에서 정상 동작하지 않거나 연결이 잦게 끊기고, 사용성이 매우 불편합니다.
2. **Windows SMB 1.0 기본 차단**: 구형 LG NAS는 보안에 취약한 **SMB 1.0 (`NT LM 0.12`)**만 지원하기 때문에, 포맷 직후의 Windows 10/11 탐색기에서는 기본 네트워크 드라이브 연결이 차단됩니다.
3. **오래된 내장 웹 관리 화면의 불편함**: NAS의 CPU·메모리 상태, 볼륨 용량, 서비스 ON/OFF, 전원 제어나 내장 광학 드라이브(CD/DVD/BD)를 다루려면 매번 구형 웹 UI에 접속해야 합니다.

보안에 취약한 SMB 1.0을 억지로 활성화하지 않고도 **설치 한 번으로 윈도우 탐색기(내 PC)에 일반 디스크처럼 쾌적하게 마운트**하고, **앱 내부의 통합 관리 콘솔에서 실시간 그래프·서비스 제어·내장 시디롬(ODD)까지 한 번에 운영**할 수 있도록 이 프로젝트를 개발했습니다.

---

## 🛠️ 개발 과정

구형 NAS의 실제 통신 특성과 최신 Windows 11의 파일시스템·보안 제약을 단계별로 분석하고 실사용 검증을 거쳐 아키텍처를 완성했습니다.

### 1. 프로토콜 및 호환성 정밀 진단
실제 LG NAS NC5 장비의 응답 프로토콜을 분석한 결과 다음 특성을 확인했습니다.
- **SMB (TCP 445)**: 구형 SMB 1.0만 응답 → 최신 Windows 기본 연결 불가.
- **FTP (TCP 21 / ProFTPD)**: `UTF-8`(한글 파일명), `MLSD`, `MDTM`, `MFMT`, `REST STREAM`(이어받기/랜덤 탐색)을 모두 안정적으로 지원. 다만 `AUTH TLS`가 구형 TLS 1.0 기반이므로 최신 클라이언트에서 거부되는 문제가 있어, 내부망 고속 연결 및 외부망 호환을 위해 **UTF-8 일반 FTP + PASV 모드**를 기본 프로토콜로 채택했습니다.
- **SFTP / SSH (TCP 2020 / OpenSSH 5.5p1)**: 암호화 연결이 필요한 경우를 위해 구형 키 교환(`diffie-hellman-group14-sha1`) 및 암호화(`aes128-ctr`, `hmac-sha1`) 호환 옵션을 자동 주입하도록 구성했습니다.
- **관리자 웹 / 내장 JSON-RPC (TCP 8000)**: Apache + Django 기반 `/ajax/` JSON-RPC 통신 구조를 분석하여, CSRF 쿠키 및 `SHA-256` 세션 인증을 처리하는 순수 Python 표준 라이브러리 기반 경량 클라이언트를 직접 구현했습니다.

### 2. 가상 드라이브 마운트 & 탐색기 고속화·안정화 아키텍처
- **WinFsp 네트워크 드라이브 모드(`--network-mode`) + `rclone` VFS 스파스 풀 캐시(`--vfs-cache-mode full`)**:
  - 구형 3.5인치 기계식 HDD가 장착된 NAS에서 로컬 디스크 모드로 마운트하면 Windows 탐색기와 Defender가 대용량 동영상·실행 파일의 썸네일/보안 스캔을 동시 실행해 탐색기 및 GPU 드라이버 프리징을 유발할 수 있습니다.
  - 기본 연결을 **Windows 네트워크 드라이브 모드 + `VFS full` 스파스 청크(`--vfs-read-chunk-size 2M`, `--vfs-read-chunk-size-limit 16M`) + `FTP concurrency=0`(rclone FTP 세마포어 데드락 방지)**으로 최적화하여, 대용량 MP4 랜덤 탐색과 이미지 미리보기, 다중 폴더 탐색을 지연 없이 처리합니다.
  - **`--attr-timeout 1s` + `force_list_hidden=true`**: Windows 탐색기에서 `새 폴더` 생성 직후 이름을 바꿀 때 발생하던 커널 속성 캐시 충돌(`0x8007045D`)과, 숨김 점파일(`.htaccess` 등)이 포함된 폴더가 삭제되지 않고 빈 껍데기로 남는 문제를 근본적으로 해결했습니다.
- **로컬 RC API 기반 안전 언마운트 & 탐색기 자동 이동**:
  - 각 마운트 프로세스에 로컬 전용(`127.0.0.1`) ephemeral RC 포트를 부여해 종료 시 `/core/quit`으로 쓰기 캐시(`--vfs-write-back 5s`)를 안전하게 플러시하며, **폴더 새로고침**(`/vfs/forget`)으로 디렉터리 목록을 즉시 갱신합니다.
  - 드라이브를 해제하거나 업데이트를 시작할 때 해당 드라이브를 열고 있는 Windows 탐색기 창을 자동으로 **내 PC**로 이동시켜 `위치를 사용할 수 없습니다` 오류 팝업을 방지합니다.
- **무평문 자격 증명 보안**: NAS 비밀번호는 **Windows DPAPI(`CryptProtectData`)**로 사용자 계정에 묶어 암호화 저장하며, 마운트 실행 시에도 평문 설정 파일 없이 프로세스 환경변수(`RCLONE_CONFIG=NUL`)와 stdin 난독화(`rclone obscure -`)만 사용합니다.

### 3. 📊 통합 NAS 관리 콘솔 & 내장 ODD(시디롬) 연동
- **실시간 텔레메트리 그래프 (`QPainter`)**: 앱 내부의 **📊 NAS 관리 콘솔** 탭에서 2.5초 주기로 **CPU 사용률 · 메모리 사용률 · 네트워크(LAN) 트래픽** 실시간 영역 그래프와 **2-Bay 볼륨 사용률 게이지**, **시스템 요약 정보(호스트명·펌웨어·가동시간·온도 등)**를 브라우저 없이 즉시 모니터링합니다.
- **내장 광학 드라이브(CD/DVD/BD ODD) 지원**: LG NAS 본체에 내장된 ODD의 디스크 삽입 여부 및 미디어 정보를 실시간으로 확인·새로고침할 수 있으며, NAS 펌웨어의 iSCSI ODD 지원 여부를 자동 감지합니다.
  - **iSCSI ODD 지원 모델**: 터미널 창 없이 백그라운드에서 **Windows iSCSI 초기자(`iscsicli`)**로 로컬 시디롬 연결 지원.
  - **NC5 (`N2R5DD2`) 등 iSCSI 미지원 모델**: 불필요한 iSCSI 버튼을 숨기고 **CD 백업·이미지 폴더(`/volume1/service/backup`) 바로 열기** 및 **DVD/BD 기록·굽기 웹** 연동을 제공합니다.
- **서비스 & 공유 폴더 & 전원 통합 제어**: FTP, 웹서버, AFP, NFS, DLNA, 토렌트, iSCSI 서비스의 상태를 확인하고 원클릭으로 ON/OFF 전환할 수 있으며, 공유 폴더 목록 조회와 안전한 NAS 재부팅·종료 기능까지 앱 내부에 통합했습니다.

### 4. 내부망 ↔ 외부망 자동 전환 및 무중단 원샷 자동 업데이트
- **자동 네트워크 전환**: 15초 주기의 경량 TCP 워치독을 통해 집(내부망 IP)에서는 초고속 로컬 연결을 유지하고, 외부로 이동하면 설정한 외부 주소(DDNS/공인 IP)로 **동일한 드라이브 문자 그대로 자동 전환·재연결**됩니다.
- **프리징 없는 원샷 자동 업데이트**:
  - GitHub Releases 최신 버전을 감지하면 **백그라운드 워커(`QThread`)**에서 UI 멈춤 없이 드라이브를 안전하게 해제하고 탐색기 창을 `내 PC`로 이동합니다.
  - **독립 업그레이드 런처(`run_upgrade.ps1`)**가 기존 `LGNasDrive.exe` 프로세스 완전 종료를 확인한 뒤 설치 프로그램을 실행하므로 파일 점유 경고가 발생하지 않으며, 설치 완료 후 **`explorer.exe`를 경유한 비권한(Non-Elevated) 자동 재실행**으로 업데이트 직후 탐색기 드라이브가 격리되는 문제를 완전히 차단했습니다.

### 5. 원클릭 인스톨러 패키징
- 다른 PC에서도 Python이나 드라이버를 따로 설치할 필요 없도록 **PyInstaller**로 독립 실행 파일(`LGNasDrive.exe`)을 빌드하고, **Inno Setup**으로 `rclone.exe` 및 공식 서명된 `WinFsp` 드라이버 설치 파일까지 하나로 묶은 **`LG_NAS_Drive_Setup.exe`**를 제작했습니다.

---

## 🧩 개발에 사용된 기술 스택

| 영역 | 기술 / 도구 | 용도 |
| :--- | :--- | :--- |
| **언어** | Python 3.12 | 앱 핵심 로직, 네트워크 진단, 마운트 제어 |
| **데스크톱 UI** | PySide6 (Qt6) | 모던 Windows 11 스타일 UI, 시스템 트레이, 멀티스레드 작업 |
| **실시간 그래프** | PySide6 `QPainter` | CPU · 메모리 · LAN 실시간 영역 그래프 및 볼륨 사용률 게이지 자체 렌더링 |
| **NAS 관리 API** | `urllib`, `http.cookiejar` | LG NAS `/ajax/` JSON-RPC 통신, CSRF/SHA-256 세션 인증, 서비스·전원·ODD 제어 |
| **가상 파일시스템** | [WinFsp](https://winfsp.dev/) | Windows 커널 모드 가상 드라이브 드라이버 |
| **VFS 마운트 엔진** | [rclone](https://rclone.org/) | FTP/SFTP 백엔드 연결, `VFS full` 스파스 캐시, RC API 제어 |
| **내장 ODD 연동** | Windows iSCSI Initiator (`iscsicli`) | NAS 내장 CD/DVD/BD 광학 드라이브를 Windows 로컬 ODD로 마운트 |
| **Windows 통합** | `pywin32`, `ctypes` (DPAPI, WinReg, WNet) | 비밀번호 DPAPI 암호화, 시작프로그램 등록, 탐색기 리다이렉트, 선택적 SMB 마운트 |
| **아이콘 생성** | Pillow | 멀티 해상도 앱 아이콘(`.ico`) 및 상태별 트레이 아이콘 동적 렌더링 |
| **테스트** | pytest | 암호화, 설정 마이그레이션, WOL 패킷, rclone 파라미터 자동화 단위 테스트 |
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
2. 연결이 완료되면 윈도우 탐색기(**내 PC**)에 지정한 드라이브 문자가 바로 나타나며, 일반 로컬 디스크처럼 **복사 · 이동 · 삭제 · 이름 변경 · 대용량 동영상 탐색 · 파일 직접 편집**이 가능합니다.
3. 특정 공유 폴더만 별도 드라이브로 추가하고 싶다면 **+ 새 드라이브 추가**를 누른 뒤 **NAS 폴더 불러오기** 버튼으로 실제 폴더 목록을 선택해 원하는 드라이브 문자(`N:`, `W:`, `Z:` 등)를 지정할 수 있습니다.

### 3단계. 외부 원격 접속 설정 팁 및 ipTIME WireGuard 버그 주의사항

> [!WARNING]
> **⚠️ ipTIME 공유기(인텔 GRX350 칩셋, 예: `AX3004ITL`) WireGuard 서버 `0.1 Mbps` 속도 저하 버그 (최신 펌웨어 업그레이드 반영 후에도 재현됨)**
> - 기가비트(1000 Mbps) 회선 환경에서도 ipTIME `AX3004ITL` 내장 WireGuard 서버 경유 시 내부 NAS 트래픽이 **`0.1 Mbps` (1 MB 수신에 86~134초)** 수준으로 급락하는 버그가 **최신 펌웨어 업그레이드 반영 이후에도 동일하게 재현**됩니다. (`NAT 켜짐`, `MTU 1280/1200`, `QoS 실행/중단`, `스마트 QoS 중단`, 포트 변경 모두 미해결)
> - 해당 공유기에서 24시간 외부 모바일·노트북 접속이 필요하다면 내장 WireGuard 및 QoS를 끄고, 연계 프로젝트인 [LG NAS Mobile](https://github.com/cybereun/lg-nas-mobile)의 **보안 강화 비표준 5자리 포트포워딩(내부 포트 80 1개만 개방, 관리자 8000·FTP 21 비개방)** 방식을 권장합니다. *(동일 5G 환경 실측 114배 이상 속도 회복 확인)*

- **방법 1 (정상 지원 공유기 / 별도 VPN 서버): WireGuard VPN**
  - WireGuard 속도 버그가 없는 공유기 또는 별도 VPN 서버 환경에서는 포트포워딩 없이 내부 IP 그대로 탐색기 드라이브를 연결할 수 있습니다.
  - 핵심 체크: `VPN 내부 통신: NAT 켜짐`, 기기별 개별 피어 생성, 클라이언트 `MTU = 1280`, `AllowedIPs = 192.168.0.0/24`, `PersistentKeepalive = 25`.
- **방법 2 (외부 노트북 · 모바일 추천): [LG NAS Mobile](https://github.com/cybereun/lg-nas-mobile) 비표준 포트 웹앱**
  - 외부 노트북에서는 크롬/엣지로 `http://<DDNS>:<5자리포트>/nas/`에 1회 접속 후 **[앱으로 설치]**하면 추가 FTP 포트 개방 없이 안전하고 빠르게 파일 업로드·다운로드·스트리밍이 가능합니다.
- **방법 3 (선택): 공유기 DDNS + FTP/SFTP 포트포워딩 (내부망 ↔ 외부망 자동 전환)**
  - 부득이하게 외부에서 탐색기 드라이브 마운트가 필요한 경우 `FTP 제어(TCP 21)`, `FTP 패시브 포트 구간`, *(선택)* `SFTP(TCP 2020)`를 설정할 수 있으나, 구형 NAS 보안상 FTP의 외부 직접 노출은 가급적 피하고 방법 1 또는 방법 2를 권장합니다.

### 4단계. 📊 NAS 관리 콘솔 & 내장 DVD 드라이브(ODD) 사용하기
1. 상단 **[📊 NAS 관리 콘솔]** 탭을 열면 설정된 관리자 계정으로 자동 연동되어 **CPU · 메모리 · LAN 실시간 그래프**, **2-Bay 볼륨 사용률**, **시스템 정보**를 2.5초 간격으로 실시간 표시합니다.
2. **💿 모던 DVD 굽기 · 관리 도구 (ODD)**:
   - **[💿 모던 DVD 굽기 · 관리 도구]**를 클릭하면 구식 2011년 LG 웹 화면을 열지 않고도 앱 안에서 **데이터 DVD 굽기**, **ISO 이미지 굽기**, **RW 디스크 초기화**, **실시간 굽기 진행 상태바 + 경과/남은 시간(ETA)**을 바로 사용할 수 있습니다.
   - NAS 펌웨어의 iSCSI ODD 지원 여부를 자동 판별하며, NC5(`N2R5DD2`)에서는 **📂 DVD 백업·이미지 폴더(`/volume1/service/backup`)** 바로 열기를 제공합니다.
3. **네트워크 서비스 & 전원 제어**:
   - FTP, 웹서버, AFP, NFS, DLNA, 토렌트 서비스의 스위치를 클릭해 웹 관리 화면 없이 즉시 켜고 끌 수 있으며, 공유 폴더 목록 조회 및 안전한 **NAS 재부팅 / 시스템 종료**도 바로 실행할 수 있습니다.
   - *(LG NAS 단일 세션 충돌 방지: 브라우저에서 관리자 웹에 로그인하거나 앱에서 웹 페이지를 열면 실시간 폴링이 자동으로 세션을 양보합니다.)*

### 5단계. 편의 기능 및 자동 업데이트 활용
- **가시적 3단계 자동 업데이트 (GitHub Releases)**: **[연결 및 계정 설정]** 탭의 **「앱 정보 및 소프트웨어 업데이트」** 카드에서 새 버전 확인 시 `1/3 다운로드 → 2/3 탐색기·드라이브 안전 정리 → 3/3 UAC 승인` 진행 창과 설치 막대를 거쳐 자동 재실행됩니다.
- **시스템 트레이 상주**: 창을 닫아도 트레이에서 드라이브 연결이 유지되며, 트레이 우클릭 메뉴에서 드라이브 열기, 전체 연결/해제, 폴더 캐시 새로고침, 관리자 웹 열기, WOL 전원 켜기, 업데이트 확인을 빠르게 실행할 수 있습니다.
- **상태 진단 및 도구 탭**: **🩺 지금 전체 진단 실행** 버튼으로 WinFsp·rclone·내부/외부 포트·FTP 로그인 상태를 한눈에 점검할 수 있으며, 로컬 VFS 캐시 정리 및 구형 SMB 1.0 활성화 도우미도 제공합니다.
- **📱 모바일 · 태블릿 연동**: 스마트폰과 태블릿에서는 연계 프로젝트인 [LG NAS Mobile](https://github.com/cybereun/lg-nas-mobile)로 파일 탐색·스트리밍·업로드 및 실시간 상태 확인이 가능합니다.

---

## 📜 버전별 업데이트 내역 (Changelog — 순차 기록)

### `v1.0.0` — 최초 정식 출시
- **[신규]** WinFsp + rclone 기반 탐색기 가상 드라이브 마운트, 내부망↔외부망 자동 전환, 멀티 드라이브 관리, DPAPI 비밀번호 암호화, WOL, 시스템 트레이, 원클릭 `LG_NAS_Drive_Setup.exe` 인스톨러 최초 공개

### `v1.0.1` — 구형 HDD 환경 탐색기/GPU 프리징 개선
- **[수정]** 기본 마운트 모드를 Windows 네트워크 드라이브(`--network-mode`)로 전환하여 구형 3.5인치 HDD NAS에서 대용량 폴더 탐색 시 발생하던 탐색기 및 GPU 드라이버 프리징 해결

### `v1.0.2` — GitHub Releases 자동 업데이트 도입
- **[신규]** GitHub Releases API 연동 자동 업데이트 확인·다운로드·무인 설치·재실행 파이프라인 구현

### `v1.0.3` — 앱 정보 및 소프트웨어 업데이트 카드 추가
- **[신규]** `[연결 및 계정 설정]` 탭에 현재 버전 확인 및 수동 업데이트 체크가 가능한 **「앱 정보 및 소프트웨어 업데이트」** 전용 카드 추가

### `v1.0.4` — UAC 설치/업데이트 직후 비권한 세션 자동 재실행
- **[수정]** 인스톨러 완료 후 `{win}\explorer.exe`를 경유해 일반 사용자 권한으로 앱을 재실행하도록 변경하여, 관리자 권한 격리로 인해 탐색기에서 드라이브가 보이지 않던 문제 해결

### `v1.0.5` — FTP 동시성 데드락 해소 & 동영상/이미지 즉시 재생·미리보기
- **[수정]** `FTP concurrency=0`(무제한) 적용으로 다중 파일 열람 시 발생하던 rclone FTP 세마포어 데드락 및 탐색기 백지 현상 해결
- **[개선]** 기본 마운트 모드를 **`VFS full` 스파스 청크(2MB~16MB)**로 전환하여 대용량 MP4 랜덤 탐색 및 PNG 미리보기 속도 대폭 향상 (기존 설정 자동 마이그레이션 포함)

### `v1.0.6` — 자동 업데이트 무한 루프 및 파일 잠금 방지
- **[수정]** 업데이트 시도 기록 기반 10분 재시도 방지 가드 추가
- **[수정]** 인스톨러에서 이미 존재하는 `vendor\*` 바이너리 덮어쓰기 스킵(`onlyifdoesntexist`) 및 `PrepareToInstall` 프로세스 정리 추가

### `v1.0.7` — 탐색기 폴더 이름 변경 및 숨김 파일 포함 삭제 수정
- **[수정]** `--attr-timeout 1s` 적용으로 탐색기에서 `새 폴더` 생성 직후 이름 변경 시 발생하던 `0x8007045D` I/O 오류 해결
- **[수정]** `force_list_hidden=true` 적용으로 숨김 점파일(`.htaccess` 등)이 포함된 폴더 삭제 시 빈 폴더가 남는 문제 해결

### `v1.0.8` — 백그라운드 언마운트 & 탐색기 팝업 방지
- **[개선]** 업데이트 전 드라이브 해제 작업을 **백그라운드 스레드(`QThread`)**로 분리하여 업데이트 중 앱 프리징 완전 해소
- **[개선]** 드라이브 언마운트 시 해당 드라이브를 열고 있는 Windows 탐색기 창을 **내 PC**로 자동 이동시켜 `위치를 사용할 수 없습니다` 팝업 방지

### `v1.1.0` — 통합 NAS 관리 콘솔 & 내장 ODD(DVD) 지원
- **[신규]** **📊 NAS 관리 콘솔** 탭 추가: LG NAS `/ajax/` JSON-RPC 직접 연동 (구형 관리자 웹 없이 앱 내 통합 운영)
- **[신규]** `QPainter` 기반 **CPU · 메모리 · 네트워크(LAN) 2.5초 실시간 그래프** 및 **2-Bay 볼륨 사용률 게이지** 구현
- **[신규]** 내장 광학 드라이브(ODD) 상태 실시간 조회, 네트워크 서비스(FTP·웹서버·AFP·NFS·DLNA·토렌트) 원클릭 ON/OFF 제어, 공유 폴더 목록 조회, 안전한 NAS 재부팅·종료 기능 추가

### `v1.1.1` — ODD 기종 자동 판별 · 디스크 다시 읽기 수정 · 백그라운드 무창 실행
- **[수정]** `main.shortcut.getMenuList` 및 포트 3260 실검증을 통해 NAS 모델별 `iSCSI ODD` 지원 여부를 자동 판별하도록 개선 (NC5 등 미지원 펌웨어에서 불필요한 iSCSI 버튼 숨김)
- **[수정]** **[🔄 디스크 다시 읽기]** 버튼이 `oddBurn.disc.getInfo:refresh`를 호출해 `"Request not supported"` 오류가 나던 버그 수정 (`oddBurn.disc.getInfo` 호출)
- **[개선]** Windows iSCSI 연결 스크립트를 `SW_HIDE` + `-WindowStyle Hidden` 백그라운드 비동기 워커(`QThread`)로 전환해 터미널 창 노출 완전 제거

### `v1.1.2` — 가시적 3단계 업데이트 진행 창 & 업그레이드 실행 신뢰성 근본 수정
- **[치명 버그 수정]** `v1.0.8`~`v1.1.1`에서 `CREATE_NO_WINDOW | DETACHED_PROCESS` 플래그 충돌로 PowerShell 업그레이드 런처가 실행되지 않고 앱만 종료되던 문제 완전 해결 → `ShellExecuteW(hwnd, "runas", ...)` 직접 호출 방식으로 교체
- **[신규]** **3단계 업데이트 진행 대화상자** 추가 (`1/3 다운로드 → 2/3 탐색기·드라이브 안전 정리 → 3/3 UAC 승인 대기`) 및 Inno Setup `/SILENT` 설치 진행 막대 표시
- **[개선]** Inno Setup `InitializeSetup()` 선행 프로세스 정리 및 `CloseApplications=force` 적용으로 파일 점유 경고 완전 차단

### `v1.1.3` — LG NAS 단일 관리자 웹 세션 충돌 방지 (브라우저 세션 양보)
- **[수정]** LG NAS 관리자 웹(포트 8000)은 `admin` 계정당 **단일 세션만 허용**하므로, 앱의 2.5초 실시간 그래프 폴링이 브라우저 세션을 강제 로그아웃시키던 현상을 근본적으로 해결
- **[개선]** 백그라운드 실시간 폴링에서 자동 재로그인(`auto_relogin`)을 비활성화해 브라우저 로그인 감지 시 즉시 세션을 양보하고 일시정지되도록 변경
- **[개선]** 앱 내 웹 열기 클릭 시 및 트레이로 숨길 때 실시간 폴링 자동 일시정지

### `v1.2.0` — 앱 내 모던 내장 DVD 드라이브 (굽기 · 관리 도구) 신설
- **[신규]** 구식 2011년 LG 웹 화면을 열지 않고도 앱 내부에서 바로 사용할 수 있는 **💿 모던 DVD 굽기 · 관리 도구 (`DvdBurnerDialog`)** 추가
  - **📁 데이터 DVD 굽기**: 2분할 모던 UI(NAS 공유 폴더 탐색기 ↔ DVD 굽기 대기열), 폴더 용량 자동 계산, 실시간 DVD 남은 공간 게이지(용량 초과 경고), 기록 후 검증 옵션 지원
  - **💿 ISO 이미지 굽기 & RW 디스크 초기화**: `/service/backup/cd-image` 및 전체 NAS 경로에서 `.iso`/`.img` 선택 후 원클릭 굽기, 기록된 디스크 내용 조회 지원
  - **🔥 실시간 굽기 진행률 막대 & 굽기 취소**: `oddBurn.progress.get` 1.5초 폴링으로 단계·진행률(%)을 실시간 표시하고 필요 시 취소 가능
- **[개선]** DVD 상태 한글 표시 고도화 (`IDLE` → `빈 공 DVD/CD 인식됨 (굽기 가능)` / `기록 가능` / `읽기 전용` + 바이트 단위 용량 자동 포맷 `4.38 GB` 등)

### `v1.2.1` — DVD 굽기 타임아웃 오류 수정 · 실시간 경과/남은 시간(ETA) · 굽기 중 자동 재연결
- **[치명 버그 수정]** LG NAS의 `oddBurn.disc.burnData`/`burnImage` 요청이 굽기 완료까지 HTTP 연결을 붙잡고 있는 특성 때문에 15초 타임아웃 팝업이 뜨며 진행률 표시가 멈추던 문제 해결 → 락 점유 없는 비동기 발사 + `oddBurn.disc.checkJob` 시작 확인으로 전환
- **[신규]** 실시간 굽기 패널에 **단계 한글 표시**(`디스크 기록 중`, `기록 후 검증 중` 등) + **경과 시간** + **예상 남은 시간(ETA)** 실시간 표시 추가
- **[신규]** DVD를 굽는 도중 창을 닫았다가 다시 열어도 **`oddBurn.disc.checkJob`으로 진행 중인 작업을 자동 감지**해 실시간 진행 막대를 이어서 표시

### `v1.2.2` — 대괄호(`[...]`) 포함 폴더 내부가 비어 보이던 치명 버그 수정
- **[치명 버그 수정]** 폴더 이름에 대괄호(`[1998]...`, `[2013]...`, `[1080p]` 등)가 포함된 경우 탐색기에서 폴더 내부 파일이 0개로 보이거나 I/O 오류(`WinError 1117`)가 발생하던 문제 완전 해결
  - **원인**: `v1.0.7`에서 활성화한 `force_list_hidden=true`가 rclone의 최신 `MLSD` 명령을 비활성화하고 구형 `LIST -a <경로>`를 강제했으며, LG NAS ProFTPD가 `LIST -a` 경로의 `[...]`을 셸 와일드카드 패턴으로 해석해 매칭 결과 0건을 반환함
  - **해결**: `RCLONE_CONFIG_LGNAS_FORCE_LIST_HIDDEN = "false"`로 전환해 RFC 3659 `MLSD`를 정상 사용하도록 복구 (대괄호 폴더 내 대용량 `.mkv`·자막 등 모든 파일 100% 정상 표시 확인)

---

## 🔒 보안 및 개인정보 처리
- 이 앱은 외부 서버로 어떠한 사용자 정보나 로그도 전송하지 않습니다(업데이트 확인 시 GitHub 공식 Releases 메타데이터만 조회).
- 모든 설정은 로컬 PC의 `%APPDATA%\LGNasDrive\config.json`에만 저장되며, 비밀번호는 **Windows DPAPI**로 암호화됩니다.
- 마운트 시 평문 비밀번호 파일이나 명령줄 인자를 남기지 않습니다.

---

## 📄 라이선스
본 프로젝트는 [MIT License](LICENSE)를 따릅니다. 번들 배포되는 오픈소스 구성요소([rclone](https://rclone.org/) — MIT, [WinFsp](https://winfsp.dev/) — GPLv3 with FLOSS exception)는 각 프로젝트의 라이선스를 따릅니다.
