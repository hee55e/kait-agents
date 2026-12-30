"""Install ~280 MB OPUS en->ko assets for same-origin offline reasoning display.
Run with Python + sentencepiece. No text is sent anywhere; only model files download.
OPUS-MT: University of Helsinki Language Technology Research Group, CC-BY-4.0.
https://huggingface.co/Helsinki-NLP/opus-mt-tc-big-en-ko
Quantized ONNX conversion: https://huggingface.co/bjkang12104/opus-mt-en-ko
Input tokenizer rebuilt from original source.spm; output IDs retain original vocab.json.
"""
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import urllib.request
import sentencepiece as sp

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / 'public/models/reasoning-en-ko'
BASE = 'https://huggingface.co/bjkang12104/opus-mt-en-ko/resolve/main/'
ORIGINAL = 'https://huggingface.co/Helsinki-NLP/opus-mt-tc-big-en-ko/resolve/main/'
EXPECTED = {
    'onnx/encoder_model_quantized.onnx': 'baf75b5905a3f7144577b7edeb45ff46501e0bd467c2d7fc5ba2b981a001e766',
    'onnx/decoder_model_merged_quantized.onnx': '8360c40db8ef16f1b17d3c0fb697f2b5ee12fafe3d3117ba2bc30157a924cf52',
}

def digest(path):
    with path.open('rb') as file:
        return hashlib.file_digest(file, 'sha256').hexdigest()

def download(url, path, expected=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and (expected is None or digest(path) == expected):
        return
    temporary = path.with_suffix(path.suffix + '.download')
    try:
        with urllib.request.urlopen(url, timeout=60) as response, temporary.open('wb') as target:
            shutil.copyfileobj(response, target)
        if expected and digest(temporary) != expected:
            raise RuntimeError('Model integrity mismatch: ' + path.name)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)

DEST.mkdir(parents=True, exist_ok=True)
for name, sha in EXPECTED.items():
    download(BASE + name, DEST / name, sha)
for name in ['config.json', 'generation_config.json', 'tokenizer_config.json', 'vocab.json']:
    download(BASE + name, DEST / name)
with tempfile.TemporaryDirectory() as temporary:
    source_path = Path(temporary) / 'source.spm'
    download(ORIGINAL + 'source.spm', source_path)
    sentencepiece = sp.SentencePieceProcessor(model_file=str(source_path))
    with urllib.request.urlopen(BASE + 'tokenizer.json', timeout=30) as response:
        template = json.load(response)
    vocab = json.loads((DEST / 'vocab.json').read_text(encoding='utf8'))
    scores = {sentencepiece.id_to_piece(i): sentencepiece.get_score(i) for i in range(sentencepiece.get_piece_size())}
    template['model']['vocab'] = [[token, scores.get(token, -100)] for token in sorted(vocab, key=vocab.get)]
    template['model']['unk_id'] = 0
    template['added_tokens'] = [dict(id=vocab[token], content=token, single_word=False, lstrip=False, rstrip=False, normalized=False, special=True) for token in ['<unk>', '</s>', '<pad>']]
    (DEST / 'tokenizer.json').write_text(json.dumps(template, ensure_ascii=False), encoding='utf8')
    source = DEST / 'source'
    source.mkdir(exist_ok=True)
    template['model']['vocab'] = [[sentencepiece.id_to_piece(i), sentencepiece.get_score(i)] for i in range(sentencepiece.get_piece_size())] + [['<pad>', 0.0]]
    (source / 'tokenizer.json').write_text(json.dumps(template, ensure_ascii=False), encoding='utf8')
    for name in ['config.json', 'tokenizer_config.json']:
        shutil.copy2(DEST / name, source / name)
runtime = ROOT / 'public/models/reasoning-runtime'
runtime.mkdir(exist_ok=True)
for name in ['ort-wasm-simd-threaded.jsep.mjs', 'ort-wasm-simd-threaded.jsep.wasm']:
    shutil.copy2(ROOT / 'node_modules/onnxruntime-web/dist' / name, runtime / name)
(DEST / 'ATTRIBUTION.txt').write_text(__doc__, encoding='utf8')
print('Verified local reasoning model prepared:', DEST)
