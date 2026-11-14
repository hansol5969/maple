"""소리 알림 — 윈도우 음성 합성(TTS)으로 말해 주기 + 경보음.

추가 설치 없이 PowerShell 의 System.Speech 를 씁니다 (한국어 음성: Microsoft Heami).
말하는 동안에도 매크로는 멈추지 않게 별도 프로세스로 띄웁니다.

테스트:  python -m core.alert
"""
import base64
import subprocess
import time

import config as C
from . import runtime as rt

_CREATE_NO_WINDOW = 0x08000000
_proc = None


def _ps_script(text: str) -> str:
    safe = text.replace("'", "''")
    return (
        "Add-Type -AssemblyName System.Speech;"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        f"$s.Volume = {int(C.ALERT_VOICE_VOLUME)}; $s.Rate = {int(C.ALERT_VOICE_RATE)};"
        "foreach ($v in $s.GetInstalledVoices()) {"
        "  if ($v.Enabled -and $v.VoiceInfo.Culture.Name -eq 'ko-KR') { $s.SelectVoice($v.VoiceInfo.Name); break } };"
        f"$s.Speak('{safe}')"
    )


def chime() -> None:
    """윈도우 알림음 (비동기 — 매크로를 멈추지 않음)."""
    try:
        import winsound
        winsound.PlaySound('SystemExclamation', winsound.SND_ALIAS | winsound.SND_ASYNC)
    except Exception:
        pass


def speaking() -> bool:
    return _proc is not None and _proc.poll() is None


def say(text: str) -> bool:
    """text 를 소리 내어 읽기 (이미 말하는 중이면 건너뜀). 실패해도 매크로엔 영향 없음."""
    global _proc
    if not C.ALERT_VOICE or speaking():
        return False
    try:
        enc = base64.b64encode(_ps_script(text).encode('utf-16-le')).decode('ascii')
        _proc = subprocess.Popen(['powershell', '-NoProfile', '-NonInteractive', '-EncodedCommand', enc],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 creationflags=_CREATE_NO_WINDOW)
        return True
    except Exception as e:
        rt.log(f'[alert] 음성 알림 실패 (경보음만 사용): {e}')
        return False


class Alarm:
    """대기하는 동안 반복 알림 — 음성은 ALERT_VOICE_EVERY_SEC 마다, 그 사이엔 경보음."""

    def __init__(self, text: str):
        self.text = text
        self.next_voice = 0.0
        self.next_beep = 0.0

    def tick(self) -> None:
        now = time.time()
        if C.ALERT_VOICE and now >= self.next_voice:
            if say(self.text):
                self.next_voice = now + C.ALERT_VOICE_EVERY_SEC
                self.next_beep = now + 3.5          # 말하는 동안은 경보음 쉬기
                return
        if now >= self.next_beep and not speaking():
            for _ in range(C.ALERT_BEEP_COUNT):
                rt.beep(1600, 180)
                rt.beep(1100, 180)
            self.next_beep = time.time() + 1.5


if __name__ == '__main__':
    print('음성 알림 테스트…')
    say(C.ALERT_TEXT_LIE)
    while speaking():
        time.sleep(0.2)
    print('끝')
