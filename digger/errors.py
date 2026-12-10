"""共通の例外。拡張（analyze / plan / execute）からも import して使う。"""


class ApiError(Exception):
    """API 呼び出しの失敗。code は英字の識別子、message は利用者に見せる日本語。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class JobCancelled(Exception):
    """ジョブが利用者の中止で止まった。progress.check() が投げる。"""
