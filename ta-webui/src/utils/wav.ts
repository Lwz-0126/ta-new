function writeAscii(view: DataView, offset: number, text: string): void {
  for (let index = 0; index < text.length; index += 1) {
    view.setUint8(offset + index, text.charCodeAt(index));
  }
}

/**
 * 把单声道 Float32 采样编码成 16bit PCM 的 WAV 字节。
 * 不依赖 DOM，方便单测直接校验文件头。
 */
export function encodePcm16Wav(samples: Float32Array, sampleRate: number): ArrayBuffer {
  const dataBytes = samples.length * 2;
  const buffer = new ArrayBuffer(44 + dataBytes);
  const view = new DataView(buffer);

  writeAscii(view, 0, "RIFF");
  view.setUint32(4, 36 + dataBytes, true);
  writeAscii(view, 8, "WAVE");
  writeAscii(view, 12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeAscii(view, 36, "data");
  view.setUint32(40, dataBytes, true);

  let offset = 44;
  for (let index = 0; index < samples.length; index += 1) {
    const sample = Math.max(-1, Math.min(1, samples[index] ?? 0));
    const pcm = sample < 0 ? Math.round(sample * 0x8000) : Math.round(sample * 0x7fff);
    view.setInt16(offset, pcm, true);
    offset += 2;
  }

  return buffer;
}

/**
 * 解析 WAV 字节算时长（秒），用于音色上传前的 3–30 秒校验。
 * 兼容 fmt 与 data 之间夹着其它 chunk、流式头 data 长度未知（按实际剩余字节算）。
 * 不是合法 WAV 返回 null。
 */
export function wavDurationSeconds(buffer: ArrayBuffer): number | null {
  if (buffer.byteLength < 44) {
    return null;
  }
  const view = new DataView(buffer);
  const tag = (offset: number): string =>
    String.fromCharCode(
      view.getUint8(offset),
      view.getUint8(offset + 1),
      view.getUint8(offset + 2),
      view.getUint8(offset + 3),
    );
  if (tag(0) !== "RIFF" || tag(8) !== "WAVE") {
    return null;
  }

  let sampleRate = 0;
  let channels = 0;
  let bitsPerSample = 0;
  let dataBytes = 0;
  let offset = 12;
  while (offset + 8 <= buffer.byteLength) {
    const chunkId = tag(offset);
    const chunkSize = view.getUint32(offset + 4, true);
    if (chunkId === "fmt " && offset + 24 <= buffer.byteLength) {
      channels = view.getUint16(offset + 10, true);
      sampleRate = view.getUint32(offset + 12, true);
      bitsPerSample = view.getUint16(offset + 22, true);
    } else if (chunkId === "data") {
      // data 长度写着 0xFFFFFFFF 或超出实际字节数（流式/未回填）时按剩余字节算
      const actual = buffer.byteLength - (offset + 8);
      dataBytes = chunkSize === 0xffffffff || chunkSize > actual ? actual : chunkSize;
      break;
    }
    offset += 8 + chunkSize + (chunkSize & 1);
  }

  const bytesPerSecond = sampleRate * channels * (bitsPerSample / 8);
  if (bytesPerSecond <= 0 || dataBytes <= 0) {
    return null;
  }
  return dataBytes / bytesPerSecond;
}
