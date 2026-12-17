"""Filesystem backend that enforces the AGENTS.md §8 and system prompt §10 file rules in code.

The prompt tells the agent what it may change; this backend refuses the rest, so a model that
ignores the prompt still cannot rewrite the user's goals and thresholds, rewrite evidence, or
rewrite past decisions.
"""
from deepagents.backends import FilesystemBackend
from deepagents.backends.protocol import DeleteResult, EditResult, FileUploadResponse, WriteResult
from deepagents.backends.utils import perform_string_replacement

from ..memory import check_agent_edit

READ_ONLY = ("/AGENTS.base.md", "/inbox/", "/receipts/", "/policies/", "/usage_logs/", "/variants/")
APPEND_ONLY = ("/outbox/", "/notifications.jsonl")
TOOL_ONLY = {"/decisions/": "판단 기록은 record_decision 도구로만 남깁니다(형식이 맞아야 재알림 금지 확인이 동작합니다)."}
MEMORY = "/AGENTS.md"


def _virtual(path: str) -> str:
    return "/" + path.lstrip("/")


class GuardedBackend(FilesystemBackend):
    def _current(self, path: str) -> str | None:
        resolved = self._resolve_path(path)
        return resolved.read_text(encoding="utf-8") if resolved.is_file() else None

    def _refusal(self, path: str, new: str) -> str | None:
        path = _virtual(path)
        if path.startswith(READ_ONLY):
            return f"{path}는 근거 자료라 읽기만 할 수 있습니다."
        for prefix, message in TOOL_ONLY.items():
            if path.startswith(prefix):
                return message
        old = self._current(path)
        if path.startswith(APPEND_ONLY) and old is not None and not new.startswith(old):
            return f"{path}는 append-only입니다. 기존 내용은 그대로 두고 뒤에만 추가하세요."
        if path == MEMORY:
            if old is None:
                return "AGENTS.md를 새로 만들 수 없습니다."
            return check_agent_edit(old, new)
        return None

    def write(self, file_path: str, content: str) -> WriteResult:
        if error := self._refusal(file_path, content):
            return WriteResult(error=error)
        return super().write(file_path, content)

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:  # noqa: FBT001, FBT002
        current = self._current(file_path)
        if current is not None:
            result = perform_string_replacement(current, old_string, new_string, replace_all)
            if isinstance(result, tuple) and (error := self._refusal(file_path, result[0])):
                return EditResult(error=error)
        elif error := self._refusal(file_path, new_string):
            return EditResult(error=error)
        return super().edit(file_path, old_string, new_string, replace_all)

    def delete(self, file_path: str) -> DeleteResult:
        return DeleteResult(error="SubGuard는 파일을 삭제하지 않습니다.")

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        return [FileUploadResponse(path=path, error="permission_denied") for path, _ in files]
