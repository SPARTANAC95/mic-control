"""Pack the verified DeepFilterNet3 ONNX export for the fixed native graph.

Run with the unpacked tmp/export directory from Rikorose/DeepFilterNet
models/DeepFilterNet3_onnx.tar.gz (Git blob 1c4f4ffe1015fbb4541433cf291234ca32338871).
Only for rebuilding weights. Normal builds use the checked-in binary.
"""
import hashlib
from pathlib import Path
import sys

import numpy as np

FILES = {
    "enc": "7c5399d3da8a50ebef1c1a0ae421b33376aa5e45d0e92df16da7e83c9c131916",
    "erb_dec": "ab669a1d10afe20911728b33053a452071042317a90581092b325da7b2f9d895",
    "df_dec": "23114ce3b0f6464b763ee62f7bb8aab6b2a129a21eabd5bcfe59413db05f278a",
}


# Only the protobuf fields in the verified export are needed.
def fields(buf):
    i = 0

    def varint():
        nonlocal i
        value = shift = 0
        while True:
            byte = buf[i]
            i += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
            shift += 7

    while i < len(buf):
        key = varint()
        wire_type = key & 7
        if wire_type == 0:
            value = varint()
        else:
            size = varint() if wire_type == 2 else {1: 8, 5: 4}[wire_type]
            value = buf[i:i + size]
            i += size
        yield key >> 3, value


def items(buf, key):
    return [v for n, v in fields(buf) if n == key]


def val(buf, key, default=None):
    return next((v for n, v in fields(buf) if n == key), default)


def text(buf, key):
    return val(buf, key, b"").decode()


def names(buf, key):
    return [name.decode() for name in items(buf, key)]


def pack(folder):
    data = bytearray()
    for name, digest in FILES.items():
        buf = (folder / (name + '.onnx')).read_bytes()
        if hashlib.sha256(buf).hexdigest() != digest:
            raise ValueError('Unexpected model: ' + name)
        graph = val(buf, 7)
        weights = {text(n, 8): n for n in items(graph, 5)}
        for node in items(graph, 1):
            op = text(node, 4)
            if op == "Constant":
                weights[text(node, 2)] = val(val(node, 5), 5)
            if op not in ('Conv', 'ConvTranspose', 'GRU', 'Einsum'):
                continue
            for key in names(node, 1)[1:4]:
                t = weights[key]
                a = np.frombuffer(val(t, 9), '<f4').reshape(items(t, 1))
                if op == 'GRU' and a.ndim == 3:
                    a = a[0].T
                if op == 'Conv' and a.ndim == 4 and a.shape[2:] == (1, 1):
                    a = a.reshape(a.shape[:2]).T
                data.extend(a.tobytes())
        if name == "enc":
            # Encoder's local signal-to-noise estimate, taken from the
            # same verified graph. This head does not modify the waveform.
            for key, shape in (("onnx::MatMul_337", [512, 1]), ("lsnr_fc.0.bias", [1])):
                t = weights[key]
                if items(t, 1) != shape:
                    raise ValueError("Unexpected local SNR head")
                data.extend(val(t, 9))
    return data


if __name__ == '__main__':
    output = Path(__file__).resolve().parents[1] / 'native' / 'src' / 'df3.bin'
    packed = pack(Path(sys.argv[1]))
    print(len(packed) // 4, 'weights')
    output.write_bytes(packed)
