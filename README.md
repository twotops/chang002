# chang002 — BTC 실시간 모니터링 루프 (BTC real-time monitoring loop)

비트코인(BTC/USDT) 실시간 시세를 감시하다가 **5분간 1.5% 이상 급변동 시 알림**을
보내고, **오더북(호가창)의 체결 강도**와 깊이 불균형을 분석해 **단기 추세**를
판단하는 자율 모니터링 시스템입니다.

* 의존성 없음(stdlib only)으로 동작하는 **순수 파이썬** 코어 — 시뮬레이터·테스트·오프라인
  데모는 바로 실행됩니다.
* 라이브 거래소 피드(Binance)는 어댑터로 분리되어 있어 `websockets`만 설치하면 됩니다.

```
src/btc_monitor/
  config.py      # 모든 임계값/튜너블 (단일 진실 공급원)
  types.py       # Trade / BookSnapshot / Alert / Side / Trend
  indicators.py  # EMA, 캔들 집계, ATR(Wilder), RollingWindow(O(1) 변동·스윙)
  orderbook.py   # 호가창 상태 + 깊이 불균형 + 건전성 검사(역전/광폭 스프레드)
  signals.py     # 체결 강도(TradeIntensity), 프리미엄(z-score), 추세 융합(TrendEngine)
  alerts.py      # (kind, severity)별 쿨다운 알림 허브 + 콘솔/JSONL 싱크
  monitor.py     # 오케스트레이터: 수집→리스크 필터→신호, SAFE 모드 워치독
  feed.py        # SimulatedFeed(결정론적) + binance_feed(라이브, lazy import)
scripts/
  simulate.py    # 2·3단계: 극단 시나리오 주입 + 자가 검증 하니스
  run.py         # 실행 진입점 (--demo / --live)
tests/
  test_monitor.py
```

## 실행

```bash
# 오프라인 데모 (의존성 없음)
python scripts/run.py --demo

# 자가 검증 시나리오 (급락/글리치/고래/피드 단절/프리미엄/처리량)
python scripts/simulate.py

# 단위 테스트
python -m unittest discover -s tests

# 라이브 (Binance BTC/USDT)
pip install websockets
python scripts/run.py --live
```

## 4단계 루프 요약

1. **데이터 수집·설계** — 체결(trade)/호가(depth) 스트림을 받아 EMA(12/26), 1분 캔들 기반
   ATR(14), 5분 롤링 변동·스윙, 호가 깊이 불균형, 시간감쇠 체결 강도를 모두 **증분(O(1))**
   으로 계산.
2. **시장 시뮬레이션·예외 주입** — 급락(Flash Crash), 단일 글리치 프린트, 고래 거래량 급증,
   거래소 프리미엄(김치 프리미엄) 변동, 피드 단절, 고부하 처리량을 `scripts/simulate.py`로
   가상 주입.
3. **자가 수정·리스크 관리** — 시뮬레이션에서 발견한 약점(거짓 신호·렉)을 코드로 교정.
   주요 보완 사항:
   * **단일 글리치 거부**: 체결가를 *호가 중간값(mid)* 과 교차 검증 — 진짜 급락은 호가도 함께
     내려가 통과, 가짜 프린트는 호가와 괴리되어 거부.
   * **거짓 변동 알림 억제**: `confirm_ticks` 연속 확인 후에만 알림(1틱 스파이크 무시).
   * **고래 왜곡 방지**: 체결 강도에서 개별 거래를 *중앙값의 N배* 로 윈저화(이전의 "총량 대비
     20%" 캡은 고래가 총량을 지배해 실패 → 수정).
   * **렉 제거**: 스윙 계산을 단조 데크로 O(1) 화, 추세 재평가를 일정 주기로 스로틀
     (틱당 O(window) → 22k+ events/s, 데이터 0건 손실).
   * **블라인드 방지**: 거부 캐스케이드 차단(연속 거부 N회 시 재동기화) — 빠른 실거래
     급락에서도 시스템이 눈멀지 않음.
   * **피드 단절 SAFE 모드**: 워치독이 staleness/호가 비건전성 감지 시 추세 신호 전면 억제.
   * **프리미엄 오탐 방지**: 상시 프리미엄은 무시하고 z-score 이탈만 경보.
   * **알림 에스컬레이션**: 쿨다운을 (종류, 심각도)별로 분리 — warning→critical 승격이
     쿨다운에 묻히지 않음.
4. **최종 시스템 출력** — 위 구조 + 스크립트. 자가 검증 7/7 시나리오, 단위 테스트 13/13 통과.

> ⚠️ 이 시스템은 **모니터링·분석·알림** 도구입니다. 실거래 주문 집행은 포함하지 않으며,
> 신호는 정보 제공용입니다. 라이브 사용 전 본인 책임 하에 충분히 검증하세요.
