# Content Processing Module

## Overview
The Content Processing module provides a unified, modular system for handling various content types in KAIT OS. It consolidates all parsing, extraction, chunking, and RAG-related functionality into a single, well-organized module.

## Architecture

### Components

#### 1. Parsers (`parsers/`)
Handles parsing of various file formats:
- **Text parsers**: Plain text, JSON, YAML, CSV/TSV
- **Document parsers**: PDF, Office documents (DOCX, PPTX, XLSX), EPUB
- **Web parsers**: HTML, web articles, YouTube content
- **Universal parser**: Automatic format detection and parsing

#### 2. Extractors (`extractors/`)
Content extraction and web crawling:
- **Web content extractor**: Multiple extraction methods (BeautifulSoup, trafilatura, readability, newspaper3k)
- **Advanced crawler**: Multi-backend web crawling (requests, selenium)

#### 3. Chunkers (`chunkers/`)
Document chunking for RAG systems:
- **Strategies**: Fixed size, sentence-based, paragraph-based, semantic, recursive, markdown-aware
- **Features**: Overlap support, metadata preservation, chunk indexing

#### 4. RAG Pipeline (`rag/`)
Complete RAG (Retrieval-Augmented Generation) pipeline:
- **Pipeline orchestration**: Search → Crawl → Extract → Chunk → Store → Retrieve
- **Embedding management**: Document embedding generation and storage
- **Retrieval optimization**: Efficient similarity search and ranking

## Usage

### Basic File Parsing
```python
from modules.content_processing import UniversalFileParser

# Parse any supported file
text, mime_type = UniversalFileParser.parse("document.pdf", file_content)
```

### Web Content Extraction
```python
from modules.content_processing.extractors import ContentExtractor

extractor = ContentExtractor()
content = await extractor.extract(url="https://example.com")
print(content.title, content.text)
```

### Document Chunking
```python
from modules.content_processing import DocumentChunker, ChunkingStrategy

chunker = DocumentChunker(
    chunk_size=1000,
    chunk_overlap=200,
    strategy=ChunkingStrategy.SEMANTIC
)
chunks = chunker.chunk_text(document_text, metadata={"source": "document.pdf"})
```

### Complete RAG Pipeline
```python
from modules.content_processing import RAGPipeline

pipeline = RAGPipeline(
    chunk_size=1000,
    chunking_strategy=ChunkingStrategy.RECURSIVE
)

# Process URLs into RAG-ready documents
documents = await pipeline.process_urls(["https://example.com"])
```

## Supported Formats

### Documents
- PDF (PyMuPDF, PDFMiner)
- Microsoft Office (DOCX, PPTX, XLSX)
- EPUB, RTF
- OpenDocument formats

### Text/Data
- Plain text (TXT, MD)
- JSON, YAML
- CSV, TSV
- XML, HTML

### Web Content
- Web articles
- YouTube videos (transcripts)
- HTML pages

### Archives
- ZIP, TAR, GZ (listing only)

## Configuration

The module respects the following environment variables:
- `CONTENT_CHUNK_SIZE`: Default chunk size (default: 1000)
- `CONTENT_CHUNK_OVERLAP`: Default overlap (default: 200)
- `CONTENT_EXTRACTION_METHOD`: Preferred extraction method
- `CONTENT_CRAWLER_BACKEND`: Preferred crawler backend

## Extension

### Adding New Parsers
1. Create a parser class inheriting from `BaseParser`
2. Implement the `parse()` method
3. Register in the parser registry

### Adding Chunking Strategies
1. Create a strategy class in `chunkers/strategies/`
2. Implement the chunking logic
3. Register in `ChunkingStrategy` enum

## Performance Considerations

- **Lazy loading**: Parsers and dependencies are loaded only when needed
- **Streaming support**: Large files are processed in chunks when possible
- **Caching**: Extracted content and chunks can be cached for repeated access
- **Async operations**: Web crawling and extraction support async/await

## Future Enhancements

- [ ] Vector database integration for embeddings
- [ ] Multi-modal content support (images, audio)
- [ ] Incremental parsing for large documents
- [ ] Custom chunking strategies via plugins
- [ ] Distributed processing support