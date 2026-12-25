/**
 * 流式 WAV 解析工具。
 *
 * 后端 `/speech/tts/stream` 返回的是连续 WAV 流：最前面 44 字节头（data 块长度写成
 * 0xFFFFFFFF，表示直到流结束），后面全是 16bit 小端单声道 PCM。浏览器不能直接把
 * 这条流交给 `<audio>`（要等全下完），所以这里解析出参数并把 PCM 转成浮点采样，
 * 由 useTts 依次排进 WebAudio 播放队列。
 */

export interface PcmFormat {
  sampleRate: number;
  channels: number;
  bitsPerSample: number;
}

export interface WavHeaderInfo {
  format: PcmFormat;
  /** PCM 数据在流中的起始字节偏移（标准 WAV 为 44） */
  dataOffset: number;
}

function readAscii(bytes: Uint8Array, offset: number, length: number): string {
  let text = "";
  for (let i = 0; i < length; i += 1) {
    text += String.fromCharCode(bytes[offset + i]!);
  }
  return text;
}

/**
 * 解析流式 WAV 头；数据还不够判断时返回 null（继续读后续字节再试）。
 * 流式头的 data 块长度是 0xFFFFFFFF，所以只能用来算 PCM 起点，不能当长度用。
 */
export function parseWavHeader(bytes: Uint8Array): WavHeaderInfo | null {
  if (bytes.length < 12) {
    return null;
  }
  if (readAscii(bytes, 0, 4) !== "RIFF" || readAscii(bytes, 8, 4) !== "WAVE") {
    throw new Error("不是有效的 WAV 音频");
  }
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  let pos = 12;
  let format: PcmFormat | null = null;
  while (pos + 8 <= bytes.length) {
    const id = readAscii(bytes, pos, 4);
    const size = view.getUint32(pos + 4, true);
    if (id === "fmt ") {
      if (pos + 24 > bytes.length) {
        return null;
      }
      const audioFormat = view.getUint16(pos + 8, true);
      const channels = view.getUint16(pos + 10, true);
      const sampleRate = view.getUint32(pos + 12, true);
      const bitsPerSample = view.getUint16(pos + 22, true);
      if (audioFormat !== 1 || bitsPerSample !== 16 || channels !== 1) {
        throw new Error("仅支持单声道 16bit PCM 音频");
      }
      format = { sampleRate, channels, bitsPerSample };
    } else if (id === "data") {
      if (format === null) {
        throw new Error("WAV 头缺少 fmt 块");
      }
      return { format, dataOffset: pos + 8 };
    }
    // data 块长度是 0xFFFFFFFF，走到这里说明不是 data；按常规块跳过
    pos += 8 + size + (size & 1);
  }
  return null;
}

export interface PcmSlice {
  samples: Float32Array;
  /** 末尾不足一个采样的半个字节，留到下一块拼起来 */
  rest: Uint8Array;
}

/** 把单声道 16bit 小端 PCM 字节转成 [-1, 1] 的浮点采样。 */
export function pcm16ToSamples(bytes: Uint8Array): PcmSlice {
  const evenLength = bytes.length - (bytes.length % 2);
  const view = new DataView(bytes.buffer, bytes.byteOffset, evenLength);
  const samples = new Float32Array(evenLength / 2);
  for (let i = 0; i < samples.length; i += 1) {
    samples[i] = view.getInt16(i * 2, true) / 32768;
  }
  return { samples, rest: bytes.subarray(evenLength) };
}

/** 拼接两块字节（处理跨块拆开的采样 / 头部）。 */
export function concatBytes(left: Uint8Array, right: Uint8Array): Uint8Array {
  if (left.length === 0) {
    return right;
  }
  if (right.length === 0) {
    return left;
  }
  const merged = new Uint8Array(left.length + right.length);
  merged.set(left, 0);
  merged.set(right, left.length);
  return merged;
}
