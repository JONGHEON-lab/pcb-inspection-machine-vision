# 머신비전 기반 PCB 부품 장착 검사 및 실시간 모니터링 시스템

Raspberry Pi와 USB 카메라로 PCB 위 부품(7-Segment, OLED, 부저, 저항)의 장착 여부를 실시간으로 검사하고,
결과를 웹 대시보드·LED·OLED·부저로 알려 주며 SQLite에 검사 이력을 남기는 시스템입니다.

- **기간**: 2026.10.14 ~ 2026.10.16 (3일)
- **인원**: 1명 (노종헌, 개인 프로젝트)
- **기술**: Python, OpenCV, NumPy, Flask, SQLite, gpiozero, luma.oled, Raspberry Pi

## 시연영상

[![시연영상 보기](https://img.youtube.com/vi/0QS1__gTrU4/hqdefault.jpg)](https://youtu.be/0QS1__gTrU4)

▶ [YouTube에서 시연영상 보기](https://youtu.be/0QS1__gTrU4)

## 주요 기능

1. **PCB 검출 및 위치 보정**: HSV 색상 마스크와 윤곽선으로 검은 배경 위 PCB의 네 모서리를 찾고, 원근 변환으로 800×640 기준 좌표에 맞춥니다.
2. **방향 자동 판별**: 0°/90°/180°/270° 후보를 모두 검사해 가장 잘 맞는 방향을 고릅니다.
3. **부품 장착 검사**: 정상 기준 이미지(`pcb_aligned_normal.jpg`)에서 잘라낸 템플릿으로 부품별 템플릿 매칭을 하고, 저항은 파란색 비율(HSV)까지 확인해 오검출을 줄입니다.
4. **안정화 판정**: 연속 프레임에서 같은 결과가 나올 때만 PASS/FAIL로 확정합니다.
5. **START 버튼 검사 기록**: 물리 버튼을 누르면 최대 5초 동안 안정된 판정을 기다려 한 건을 SQLite에 저장하고, 처리 중 중복 입력은 무시합니다.
6. **현장 알림**: PASS/FAIL LED, SSD1306 OLED 결과 표시, FAIL 시 440Hz 경고음 3회.
7. **웹 모니터링 (Flask)**: 원본·보정 영상 MJPEG 스트리밍, 부품별 실시간 점수, 검사 이력 페이지(`/history`).
8. **멀티스레드 구조**: 카메라 처리, OLED 갱신, 부저를 별도 스레드로 분리해 영상 처리 지연을 막습니다.

## 하드웨어 구성

| 장치 | 연결 (BCM 기준) |
|---|---|
| Raspberry Pi | Raspberry Pi OS, Python 3.13 |
| USB 카메라 | `/dev/video0`, MJPEG 1280×720 |
| START 버튼 | GPIO23 (내부 풀업, 누르면 GND) |
| PASS LED (초록) | GPIO17 |
| FAIL LED (빨강) | GPIO27 |
| 부저 | GPIO22 (TonalBuzzer) |
| OLED | SSD1306 128×64, I2C 버스 1, 주소 0x3C |

검사 대상 부품: 7SEG, OLED, BUZZER, RESISTOR

## 파일 구성

```text
├── app_four_live_start_led_oled_buzzer.py  # Flask 앱 + 카메라/GPIO/OLED/부저 스레드
├── pcb_alignment.py                        # PCB 모서리 검출, 카메라 설정
├── four_parts_check.py                     # 부품 영역·임계값, 템플릿 매칭 검사
├── inspection_db.py                        # SQLite 검사 이력 저장·조회
├── pcb_aligned_normal.jpg                  # 800×640 정상 기준 이미지
├── templates/                              # index.html(실시간 화면), history.html(이력)
└── requirements.txt
```

## 실행 방법 (Raspberry Pi)

```bash
sudo apt update
sudo apt install python3-venv python3-opencv python3-numpy python3-lgpio
python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python app_four_live_start_led_oled_buzzer.py
```

- 카메라 연결, I2C 활성화, GPIO·I2C·카메라 접근 권한이 필요합니다.
- 브라우저에서 `http://localhost:5000` (같은 네트워크에서는 `http://<라즈베리파이 IP>:5000`)을 엽니다.
- 첫 실행 시 `inspection_history.db`가 자동으로 생성됩니다. 종료는 `Ctrl+C`.
- 확인한 환경: Python 3.13.5, OpenCV 4.10.0, NumPy 2.2.4
- 검사 임계값과 부품 영역은 `four_parts_check.py`, PCB 검출·카메라 설정은 `pcb_alignment.py`에서 바꿀 수 있습니다. 촬영 환경이나 보드가 바뀌면 기준 이미지와 검사 영역을 다시 맞춰야 합니다.

