import sys
from collections import Counter
from pathlib import Path

from PIL import Image

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evals.golden_dataset.schema import GoldenManifest, GoldenPage, resolve_dataset_dir


def validate_dataset(dataset_dir: Path | None = None) -> dict[str, object]:
    """Validate manifest, image dimensions, block schemas, and cross-page dependencies."""
    root = dataset_dir or resolve_dataset_dir()
    manifest_path = root / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Missing manifest: {manifest_path}")

    manifest = GoldenManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    pages: dict[str, GoldenPage] = {}
    block_types: Counter[str] = Counter()
    origins: Counter[str] = Counter()
    categories: Counter[str] = Counter()
    hires_blocks = 0
    ask_queries = 0

    for entry in manifest.pages:
        if entry.page_id in pages:
            raise ValueError(f"Duplicate page_id in manifest: {entry.page_id!r}")

        img_path = root / entry.image_file
        label_path = root / entry.label_file
        if not img_path.exists():
            raise FileNotFoundError(f"Missing image file: {img_path}")
        if not label_path.exists():
            raise FileNotFoundError(f"Missing label file: {label_path}")

        page = GoldenPage.model_validate_json(label_path.read_text(encoding="utf-8"))
        if page.page_id != entry.page_id:
            raise ValueError(
                f"page_id mismatch: manifest={entry.page_id!r}, label={page.page_id!r}"
            )
        if page.image_file != entry.image_file:
            raise ValueError(
                f"image_file mismatch on {entry.page_id!r}: "
                f"manifest={entry.image_file!r}, label={page.image_file!r}"
            )
        if page.category != entry.category or page.source_origin != entry.source_origin:
            raise ValueError(f"Metadata mismatch between manifest and label for {entry.page_id!r}")

        with Image.open(img_path) as img:
            w, h = img.size
        if (w, h) != (page.width, page.height):
            raise ValueError(
                f"Image dimension mismatch on {entry.page_id!r}: "
                f"actual=({w}, {h}), label=({page.width}, {page.height})"
            )

        pages[page.page_id] = page
        origins[page.source_origin] += 1
        categories[page.category] += 1
        ask_queries += len(page.ask_queries)
        for blk in page.blocks:
            block_types[blk.type] += 1
            if blk.needs_hires_read:
                hires_blocks += 1

    # Validate cross-block & cross-page dependency references.
    for page_id, page in pages.items():
        local_ids = {b.block_id for b in page.blocks}
        for blk in page.blocks:
            for dep in blk.depends_on:
                if ":" in dep:
                    target_page_id, target_block_id = dep.split(":", 1)
                    target_page = pages.get(target_page_id)
                    if target_page is None or not any(
                        b.block_id == target_block_id for b in target_page.blocks
                    ):
                        raise ValueError(
                            f"Unresolved cross-page dependency {dep!r} "
                            f"in {page_id}:{blk.block_id}"
                        )
                elif dep not in local_ids:
                    raise ValueError(
                        f"Unresolved local dependency {dep!r} in {page_id}:{blk.block_id}"
                    )

    return {
        "page_count": len(pages),
        "total_blocks": sum(block_types.values()),
        "hires_blocks": hires_blocks,
        "ask_queries": ask_queries,
        "block_types": dict(sorted(block_types.items())),
        "origins": dict(sorted(origins.items())),
        "categories": dict(sorted(categories.items())),
    }


def main() -> int:
    stats = validate_dataset()
    print(f"Golden dataset valid: {stats['page_count']} pages, {stats['total_blocks']} blocks")
    print(f"  Hi-res math/table blocks: {stats['hires_blocks']}")
    print(f"  Circle & Ask eval queries: {stats['ask_queries']}")
    print(f"  Source origins: {stats['origins']}")
    print(f"  Categories: {stats['categories']}")
    print(f"  Block types ({len(stats['block_types'])}/9): {stats['block_types']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
