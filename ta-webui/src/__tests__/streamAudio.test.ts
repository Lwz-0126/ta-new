import { describe, expect, it } from "vite-plus/test";

import { concatBytes, parseWavHeader, pcm16ToSamples } from "@/utils/streamAudio.ts";

function buildHeader(sampleRate: number): Uint8Array {
  const bytes = new Uint8Array(44);
  const view = new DataView(bytes.buffer);
  const writeAscii = (offset: number, text: string): void => {
    for (let i = 0; i < text.length; i += 1) {
      bytes[offset + i] = text.charCodeAt(i);
    }
  };

  writeAscii(0, "RIFF");
  view.setUint32(4, 0xffffffff, true);
  writeAscii(8, "WAVE");
  writeAscii(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeAscii(36, "data");
  view.setUint32(40, 0xffffffff, true);
  return bytes;
}

describe("utils/streamAudio", () => {
  it("waits for enough bytes before parsing the streaming WAV header", () => {
    const header = buildHeader(44_100);

    expect(parseWavHeader(header.subarray(0, 20))).toBeNull();
    expect(parseWavHeader(header)).toEqual({
      format: { sampleRate: 44_100, channels: 1, bitsPerSample: 16 },
      dataOffset: 44,
    });
  });

  it("rejects payloads that are not RIFF/WAVE", () => {
    const bytes = new Uint8Array(44);
    expect(() => parseWavHeader(bytes)).toThrow("不是有效的 WAV 音频");
  });

  it("converts 16bit little-endian PCM to float samples and keeps an odd trailing byte", () => {
    const pcm = new Uint8Array([0x00, 0x00, 0x00, 0x40, 0x00, 0x80, 0x7f]);

    const { samples, rest } = pcm16ToSamples(pcm);

    expect(Array.from(samples)).toEqual([0, 0.5, -1]);
    expect(Array.from(rest)).toEqual([0x7f]);

    // 拼上下一块后可以组成完整采样：0x7f 0x80 = -32641
    const merged = concatBytes(rest, new Uint8Array([0x80]));
    expect(Array.from(pcm16ToSamples(merged).samples)).toEqual([-32641 / 32768]);
    expect(pcm16ToSamples(merged).rest.length).toBe(0);
  });

  it("concatenates byte chunks across network boundaries", () => {
    const merged = concatBytes(new Uint8Array([1, 2]), new Uint8Array([3]));
    expect(Array.from(merged)).toEqual([1, 2, 3]);
    expect(Array.from(concatBytes(new Uint8Array(0), new Uint8Array([9])))).toEqual([9]);
  });
});
