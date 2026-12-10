//! The engine's chat matmul has no BF16 kernel, and the published gemma4:e2b
//! GGUF has one BF16 tensor (RESULTS.md). We serve a copy with every BF16
//! tensor rewritten as F16: same byte size, same offsets, so only those
//! bytes and the dtype fields change.

use std::fs::{self, File, OpenOptions};
use std::io::{BufReader, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::Mutex;

const GGML_F16: u32 = 1;
const GGML_BF16: u32 = 30;
const F16_MAX: f32 = 65504.0;

/// Name of the fixed copy, next to the original in our model folder.
pub fn fixed_path(dir: &Path, file_name: &str) -> PathBuf {
    dir.join(format!("{file_name}.f16"))
}

/// Makes `target` from `source` unless it exists: checks the source digest,
/// clones it to `<target>.partial`, converts, renames. A crash leaves at
/// most a `.partial`, which the next call rebuilds. Blocking.
pub fn ensure_fixed(source: &Path, target: &Path, digest_hex: &str) -> Result<(), String> {
    static ONE_AT_A_TIME: Mutex<()> = Mutex::new(());
    let _guard = ONE_AT_A_TIME.lock().unwrap_or_else(|e| e.into_inner());
    if target.exists() {
        return Ok(());
    }
    let got = crate::models::sha256_file(source).map_err(|e| format!("hash source: {e}"))?;
    if got != digest_hex {
        return Err(format!("source digest is {got}, expected {digest_hex}"));
    }
    let partial = PathBuf::from(format!("{}.partial", target.display()));
    let _ = fs::remove_file(&partial);
    fs::copy(source, &partial).map_err(|e| format!("copy: {e}"))?; // APFS clone when possible
    let result = convert_bf16_tensors(&partial).and_then(|_| {
        fs::rename(&partial, target).map_err(|e| format!("rename: {e}"))
    });
    if result.is_err() {
        let _ = fs::remove_file(&partial);
    }
    result
}

/// Rewrites every BF16 tensor of a GGUF file as F16, in place. Returns how
/// many were converted. Fails (file unchanged) if a value does not fit F16.
pub fn convert_bf16_tensors(path: &Path) -> Result<usize, String> {
    let (tensors, data_start) = read_tensor_table(path).map_err(|e| format!("GGUF header: {e}"))?;
    let mut file = OpenOptions::new().read(true).write(true).open(path).map_err(|e| e.to_string())?;
    let mut converted = Vec::new();
    for t in tensors.iter().filter(|t| t.dtype == GGML_BF16) {
        let mut raw = vec![0u8; t.count as usize * 2];
        file.seek(SeekFrom::Start(data_start + t.offset)).map_err(|e| e.to_string())?;
        file.read_exact(&mut raw).map_err(|e| e.to_string())?;
        for pair in raw.chunks_exact_mut(2) {
            let value = f32::from_bits((u16::from_le_bytes([pair[0], pair[1]]) as u32) << 16);
            if value.is_finite() && value.abs() >= F16_MAX {
                return Err(format!("a value of {} does not fit F16", t.name));
            }
            pair.copy_from_slice(&f32_to_f16(value).to_le_bytes());
        }
        converted.push((t, raw));
    }
    for (t, raw) in &converted {
        file.seek(SeekFrom::Start(data_start + t.offset)).map_err(|e| e.to_string())?;
        file.write_all(raw).map_err(|e| e.to_string())?;
        file.seek(SeekFrom::Start(t.dtype_pos)).map_err(|e| e.to_string())?;
        file.write_all(&GGML_F16.to_le_bytes()).map_err(|e| e.to_string())?;
    }
    file.sync_all().map_err(|e| e.to_string())?;
    Ok(converted.len())
}

struct TensorInfo {
    name: String,
    dtype: u32,
    dtype_pos: u64,
    offset: u64,
    count: u64,
}

struct Reader {
    r: BufReader<File>,
    pos: u64,
}

impl Reader {
    fn bytes(&mut self, n: usize) -> std::io::Result<Vec<u8>> {
        let mut b = vec![0u8; n];
        self.r.read_exact(&mut b)?;
        self.pos += n as u64;
        Ok(b)
    }
    fn u32(&mut self) -> std::io::Result<u32> {
        Ok(u32::from_le_bytes(self.bytes(4)?.try_into().unwrap()))
    }
    fn u64(&mut self) -> std::io::Result<u64> {
        Ok(u64::from_le_bytes(self.bytes(8)?.try_into().unwrap()))
    }
    fn string(&mut self) -> std::io::Result<String> {
        let len = self.u64()? as usize;
        Ok(String::from_utf8_lossy(&self.bytes(len)?).into_owned())
    }
    fn skip_value(&mut self, ty: u32) -> std::io::Result<()> {
        let n = match ty {
            0 | 1 | 7 => 1,
            2 | 3 => 2,
            4 | 5 | 6 => 4,
            10 | 11 | 12 => 8,
            8 => return self.string().map(|_| ()),
            9 => {
                let elem = self.u32()?;
                for _ in 0..self.u64()? {
                    self.skip_value(elem)?;
                }
                return Ok(());
            }
            _ => {
                return Err(std::io::Error::new(std::io::ErrorKind::InvalidData, "bad GGUF value type"));
            }
        };
        self.bytes(n).map(|_| ())
    }
}

fn read_tensor_table(path: &Path) -> std::io::Result<(Vec<TensorInfo>, u64)> {
    let mut r = Reader { r: BufReader::new(File::open(path)?), pos: 0 };
    if r.bytes(4)? != b"GGUF" {
        return Err(std::io::Error::new(std::io::ErrorKind::InvalidData, "not a GGUF file"));
    }
    let _version = r.u32()?;
    let n_tensors = r.u64()?;
    let n_kv = r.u64()?;
    let mut alignment = 32u64;
    for _ in 0..n_kv {
        let key = r.string()?;
        let ty = r.u32()?;
        if key == "general.alignment" && ty == 4 {
            alignment = r.u32()? as u64;
        } else {
            r.skip_value(ty)?;
        }
    }
    let mut tensors = Vec::new();
    for _ in 0..n_tensors {
        let name = r.string()?;
        let mut count = 1u64;
        for _ in 0..r.u32()? {
            count *= r.u64()?;
        }
        let dtype_pos = r.pos;
        let dtype = r.u32()?;
        let offset = r.u64()?;
        tensors.push(TensorInfo { name, dtype, dtype_pos, offset, count });
    }
    Ok((tensors, r.pos.div_ceil(alignment) * alignment))
}

/// f32 → IEEE half, round to nearest even.
pub fn f32_to_f16(x: f32) -> u16 {
    let b = x.to_bits();
    let sign = ((b >> 16) & 0x8000) as u16;
    let exp = ((b >> 23) & 0xff) as i32;
    let man = b & 0x7f_ffff;
    if exp == 255 {
        return sign | 0x7c00 | if man != 0 { 0x200 } else { 0 };
    }
    let e = exp - 127 + 15;
    if e >= 31 {
        return sign | 0x7c00;
    }
    if e <= 0 {
        if e < -10 {
            return sign;
        }
        let m = man | 0x80_0000;
        let shift = (14 - e) as u32;
        let mut h = m >> shift;
        let rem = m & ((1 << shift) - 1);
        let half = 1 << (shift - 1);
        if rem > half || (rem == half && h & 1 == 1) {
            h += 1;
        }
        return sign | h as u16;
    }
    let mut h = ((e as u32) << 10) | (man >> 13);
    let rem = man & 0x1fff;
    if rem > 0x1000 || (rem == 0x1000 && h & 1 == 1) {
        h += 1;
    }
    sign | h as u16
}

#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};

    fn bf16(v: f32) -> [u8; 2] {
        ((v.to_bits() >> 16) as u16).to_le_bytes()
    }

    /// A GGUF with one string KV, a 4-value BF16 tensor and a 2-value F32 one.
    fn tiny_gguf(values: [f32; 4]) -> Vec<u8> {
        let mut h = Vec::new();
        h.extend(b"GGUF");
        h.extend(3u32.to_le_bytes());
        h.extend(2u64.to_le_bytes()); // tensors
        h.extend(1u64.to_le_bytes()); // kv
        for (k, v) in [("general.name", "t")] {
            h.extend((k.len() as u64).to_le_bytes());
            h.extend(k.as_bytes());
            h.extend(8u32.to_le_bytes());
            h.extend((v.len() as u64).to_le_bytes());
            h.extend(v.as_bytes());
        }
        for (name, dtype, n, off) in [("a.weight", GGML_BF16, 4u64, 0u64), ("b.weight", 0, 2, 32)] {
            h.extend((name.len() as u64).to_le_bytes());
            h.extend(name.as_bytes());
            h.extend(1u32.to_le_bytes());
            h.extend(n.to_le_bytes());
            h.extend(dtype.to_le_bytes());
            h.extend(off.to_le_bytes());
        }
        h.resize(h.len().div_ceil(32) * 32, 0);
        for v in values {
            h.extend(bf16(v));
        }
        h.resize(h.len() + 24, 0); // pad to the F32 tensor at +32
        h.extend(7.5f32.to_le_bytes());
        h.extend((-1.0f32).to_le_bytes());
        h
    }

    #[test]
    fn half_conversion() {
        assert_eq!(f32_to_f16(1.0), 0x3c00);
        assert_eq!(f32_to_f16(-2.0), 0xc000);
        assert_eq!(f32_to_f16(0.5), 0x3800);
        assert_eq!(f32_to_f16(65504.0), 0x7bff);
        assert_eq!(f32_to_f16(2f32.powi(-24)), 0x0001);
        assert_eq!(f32_to_f16(0.0), 0);
        assert_eq!(f32_to_f16(0.8164), 0x3a88);
    }

    #[test]
    fn converts_only_bf16_tensors_in_place() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("m.gguf");
        let bytes = tiny_gguf([1.0, -2.0, 0.5, 0.8164]);
        std::fs::write(&path, &bytes).unwrap();
        assert_eq!(convert_bf16_tensors(&path).unwrap(), 1);
        let out = std::fs::read(&path).unwrap();
        assert_eq!(out.len(), bytes.len());
        let (tensors, start) = read_tensor_table(&path).unwrap();
        assert_eq!(tensors[0].dtype, GGML_F16);
        assert_eq!(tensors[1].dtype, 0);
        let s = start as usize;
        let halves: Vec<u16> = out[s..s + 8].chunks(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
        let last = f32_to_f16(f32::from_bits(0.8164f32.to_bits() & 0xffff_0000));
        assert_eq!(halves, vec![0x3c00, 0xc000, 0x3800, last]);
        assert_eq!(&out[s + 32..], &bytes[s + 32..]); // F32 tensor untouched
        assert_eq!(convert_bf16_tensors(&path).unwrap(), 0); // nothing left to do
    }

    #[test]
    fn refuses_values_too_large_for_f16() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("m.gguf");
        let bytes = tiny_gguf([1.0, 70000.0, 0.0, 0.0]);
        std::fs::write(&path, &bytes).unwrap();
        assert!(convert_bf16_tensors(&path).is_err());
        assert_eq!(std::fs::read(&path).unwrap(), bytes);
    }

    #[test]
    fn ensure_fixed_checks_the_digest_and_is_resume_safe() {
        let dir = tempfile::tempdir().unwrap();
        let source = dir.path().join("sha256-x");
        let bytes = tiny_gguf([1.0, -2.0, 0.5, 0.25]);
        std::fs::write(&source, &bytes).unwrap();
        let hex: String = Sha256::digest(&bytes).iter().map(|b| format!("{b:02x}")).collect();
        let target = fixed_path(dir.path(), "sha256-x");
        assert!(ensure_fixed(&source, &target, &"0".repeat(64)).is_err());
        assert!(!target.exists());
        // A partial copy from an interrupted run is replaced.
        std::fs::write(format!("{}.partial", target.display()), b"junk").unwrap();
        ensure_fixed(&source, &target, &hex).unwrap();
        assert_eq!(read_tensor_table(&target).unwrap().0[0].dtype, GGML_F16);
        assert_eq!(std::fs::read(&source).unwrap(), bytes); // original untouched
        assert!(!PathBuf::from(format!("{}.partial", target.display())).exists());
        ensure_fixed(&source, &target, &hex).unwrap(); // present: no work
    }
}
