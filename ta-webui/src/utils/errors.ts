import { ApiError } from "@/types/errors.ts";

/**
 * 把任意异常收敛成一句可展示的中文。
 *
 * 只负责提示文案，不替调用方判断 status；需要区分错误类型时直接用 ApiError。
 * 第二个参数是"不是 Error 实例"时的兜底，不是覆盖 ApiError.message。
 */
export function errorMessage(error: unknown, fallback = "未知错误"): string {
  if (error instanceof ApiError) {
    return error.message;
  }

  if (error instanceof Error) {
    return error.message;
  }

  return fallback;
}

/**
 * 只展示服务端明确的业务文案（ApiError），其余异常一律用固定兜底。
 * 用于登录这类不能让内部错误直接暴露给用户的表单。
 */
export function apiErrorMessage(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback;
}

/**
 * 语音接口的展示文案：远端不可用 / 处理失败给面向用户的提示，其余沿用接口错误。
 */
export function speechErrorMessage(error: unknown, kind: "tts" | "asr"): string {
  if (error instanceof ApiError) {
    if (error.code === "SPEECH_UNAVAILABLE") {
      return kind === "tts"
        ? "语音合成服务暂不可用，请稍后再试"
        : "语音识别服务暂不可用，请稍后再试";
    }
    if (error.code === "SPEECH_FAILED") {
      // 服务端可能把上游状态码/堆栈片段放在 detail 里，不适合直接展示；留在控制台便于排障
      console.warn("[speech] service failed:", kind, error.message);
      return kind === "tts"
        ? "语音合成失败，请稍后再试"
        : "语音识别失败，请重试（音频可能过短或无法解析）";
    }
  }
  return errorMessage(error, kind === "tts" ? "语音合成失败" : "语音识别失败");
}

/**
 * 音色管理接口的展示文案：服务不可用 / 处理失败用固定文案，其余业务错误
 * （校验不通过、重名、受保护、不存在）直接展示服务端的中文 detail。
 */
export function voiceErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === "SPEECH_UNAVAILABLE") {
      return "语音服务暂不可用，请稍后再试";
    }
    if (error.code === "SPEECH_FAILED") {
      console.warn("[speech] voice operation failed:", error.message);
      return "音色服务处理失败，请稍后再试";
    }
    return error.message;
  }
  return errorMessage(error, "音色操作失败");
}

/**
 * 麦克风权限 / 设备异常的中文提示。
 *
 * getUserMedia 拒绝时抛 DOMException(NotAllowedError)，直接展示 message 是
 * 英文 "Permission denied" 之类的，需要按 name 映射成用户能看懂的中文。
 */
export function micErrorMessage(cause: unknown): string {
  const name =
    typeof cause === "object" && cause !== null && "name" in cause
      ? String((cause as { name: unknown }).name)
      : "";
  if (name === "NotAllowedError" || name === "SecurityError" || name === "PermissionDeniedError") {
    return "麦克风权限被拒绝，请在浏览器设置里允许";
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError") {
    return "没有找到可用的麦克风设备";
  }
  if (name === "NotReadableError" || name === "TrackStartError") {
    return "麦克风被其他程序占用，请关闭后重试";
  }
  if (name === "OverconstrainedError") {
    return "当前麦克风不满足录音要求，请更换设备后重试";
  }
  return errorMessage(cause, "录音失败");
}
