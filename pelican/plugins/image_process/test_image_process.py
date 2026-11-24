import json
import os
from pathlib import Path
import shutil
import subprocess
import warnings

from bs4 import BeautifulSoup
from PIL import Image, UnidentifiedImageError
import pytest

from pelican.plugins.image_process import (
    ExifTool,
    compute_paths,
    get_srcset_descriptor,
    get_target_filename,
    harvest_images_in_fragment,
    process_image,
    process_metadata,
    set_default_settings,
    try_open_image,
)

# Prepare test image constants.
HERE = Path(__file__).resolve().parent
TEST_DATA = HERE.joinpath("test_data").resolve()

SUPPORTED_TRANSPARENT_IMAGE_FORMATS = ["png", "webp"]
SUPPORTED_IMAGE_FORMATS = [*SUPPORTED_TRANSPARENT_IMAGE_FORMATS, "jpg"]
SUPPORTED_EXIF_IMAGE_FORMATS = ["png", "jpg"]  # Exiftool cannot write webp images.

TRANSFORM_TEST_IMAGES = [
    TEST_DATA.joinpath(f"{file}.png").resolve()
    for file in ["pelican-bird", "black-borders", "alpha-borders"]
]
FILE_FORMAT_TEST_IMAGES = [
    TEST_DATA.joinpath(f"pelican-bird.{ext}").resolve()
    for ext in SUPPORTED_IMAGE_FORMATS
]
FILE_FORMAT_TEST_IMAGES = FILE_FORMAT_TEST_IMAGES + [
    TEST_DATA.joinpath(f"alpha-borders.{ext}").resolve()
    for ext in SUPPORTED_TRANSPARENT_IMAGE_FORMATS
]
EXIF_TEST_IMAGES = [
    TEST_DATA.joinpath("exif", f"pelican-bird.{ext}").resolve()
    for ext in SUPPORTED_EXIF_IMAGE_FORMATS
]
NOEXIF_TEST_IMAGES = [
    TEST_DATA.joinpath("noexif", f"pelican-bird.{ext}").resolve()
    for ext in SUPPORTED_EXIF_IMAGE_FORMATS
]
FORMAT_TEST_IMAGES_JPG = [
    TEST_DATA.joinpath(f"{file}.jpg").resolve()
    for file in ["pelican-bird", "black-borders"]
]
EXIF_ORIENTATION_TEST_IMAGES = [
    TEST_DATA.joinpath("exif", f"pelican-bird-rot90.{ext}").resolve()
    for ext in SUPPORTED_EXIF_IMAGE_FORMATS
]
TRANSFORM_RESULTS = TEST_DATA.joinpath("results").resolve()

# Register all supported transforms.
SINGLE_TRANSFORMS = {
    "crop": ["crop 350 250 650 450"],
    "flip_horizontal": ["flip_horizontal"],
    "flip_vertical": ["flip_vertical"],
    "grayscale": ["grayscale"],
    "resize": ["resize 200 250"],
    "rotate": ["rotate 20"],
    "scale_in": ["scale_in 200 250 False"],
    "scale_out": ["scale_out 200 250 False"],
    "blur": ["blur"],
    "contour": ["contour"],
    "detail": ["detail"],
    "edge_enhance": ["edge_enhance"],
    "edge_enhance_more": ["edge_enhance_more"],
    "emboss": ["emboss"],
    "find_edges": ["find_edges"],
    "smooth": ["smooth"],
    "smooth_more": ["smooth_more"],
    "sharpen": ["sharpen"],
}

FORMAT_TRANSFORMS = {
    "scale_in_webp": {
        "type": "image",
        "ops": ["scale_in 200 250 False"],
        "output-format": "webp",
    },
    "scale_in_avif": {
        "type": "image",
        "ops": ["scale_in 200 250 False"],
        "output-format": "avif",
    },
}

# The expected sizes of the transformed images.
EXPECTED_SIZES = {
    "crop": (300, 200),
    "resize": (200, 250),
    "rotate": (1226, 1072),
    "scale_in": (200, 150),
    "scale_out": (333, 250),
}


def get_settings(**kwargs):
    """Provide tweaked setting dictionaries for testing.

    Set keyword arguments to override specific settings.
    """
    DEFAULT_CONFIG = {
        "PATH": HERE,
        "OUTPUT_PATH": "output",
        "static_content": {},
        "filenames": {},
        "SITEURL": "https://www.example.com",
        "IMAGE_PROCESS": SINGLE_TRANSFORMS,
    }
    settings = DEFAULT_CONFIG.copy()
    settings.update(kwargs)
    set_default_settings(settings)
    return settings


def test_undefined_transform():
    settings = get_settings()
    tag = "<img class='image-process-undefined' src='/tmp/test.jpg' />"
    with pytest.raises(RuntimeError):
        harvest_images_in_fragment(tag, settings)


@pytest.mark.parametrize("transform_id, transform_params", SINGLE_TRANSFORMS.items())
@pytest.mark.parametrize("image_path", TRANSFORM_TEST_IMAGES)
def test_all_transforms(tmp_path, transform_id, transform_params, image_path):
    """Test the raw transform and their results on images."""
    settings = get_settings()

    image_name = image_path.name
    destination_path = tmp_path.joinpath(transform_id, image_name)
    expected_path = TRANSFORM_RESULTS.joinpath(transform_id, image_name)

    process_image((str(image_path), str(destination_path), transform_params), settings)

    transformed = Image.open(destination_path)
    expected = Image.open(expected_path)

    assert transformed.size == expected.size

    # We need to make our tests slightly tolerant because
    # the `detail` and `smooth_more` filters are slightly different in Pillow 10.3+
    # depending on the platform on which they are run.
    if transformed.mode == "RGB":
        for _, (transformed_pixel, expected_pixel) in enumerate(
            zip(transformed.getdata(), expected.getdata(), strict=False)
        ):
            assert abs(transformed_pixel[0] - expected_pixel[0]) <= 1
            assert abs(transformed_pixel[1] - expected_pixel[1]) <= 1
            assert abs(transformed_pixel[2] - expected_pixel[2]) <= 1
    elif transformed.mode == "RGBA":
        for _, (transformed_pixel, expected_pixel) in enumerate(
            zip(transformed.getdata(), expected.getdata(), strict=False)
        ):
            assert abs(transformed_pixel[0] - expected_pixel[0]) <= 1
            assert abs(transformed_pixel[1] - expected_pixel[1]) <= 1
            assert abs(transformed_pixel[2] - expected_pixel[2]) <= 1
            assert abs(transformed_pixel[3] - expected_pixel[3]) <= 1
    elif transformed.mode == "L":
        for _, (transformed_pixel, expected_pixel) in enumerate(
            zip(transformed.getdata(), expected.getdata(), strict=False)
        ):
            assert abs(transformed_pixel - expected_pixel) <= 1
    else:
        raise ValueError(f"Unsupported image mode: {transformed.mode}")


COMPLEX_FORMAT_TRANSFORMS = {
    "short_webp": (["scale_in 300 300 True"], "webp"),
    "resp_top_webp": {
        "type": "responsive-image",
        "output-format": "webp",
        "srcset": [
            ("1x", ["scale_in 800 600 True"]),
            ("2x", ["scale_in 1600 1200 True"]),
        ],
        "default": "1x",
    },
    "resp_no_top": {
        "type": "responsive-image",
        "srcset": [
            ("1x", ["scale_in 800 600 True"]),
            ("2x", ["scale_in 1600 1200 True"], "webp"),
        ],
        "default": "1x",
    },
    "resp_per_entry_mixed": {
        "type": "responsive-image",
        "srcset": [
            ("1x", ["scale_in 800 600 True"], "webp"),
            ("2x", ["scale_in 1600 1200 True"], "avif"),
            ("4x", ["scale_in 3200 2400 True"], "original"),
        ],
        "default": "1x",
    },
    "resp_custom_default_jpg": {
        "type": "responsive-image",
        "srcset": [
            ("1x", ["scale_in 800 600 True"]),
        ],
        "default": (["scale_in 400 300 True"], "jpg"),
    },
    "resp_mixed_top_and_entry": {
        "type": "responsive-image",
        "output-format": "jpg",
        "srcset": [
            ("1x", ["scale_in 800 600 True"]),
            ("2x", ["scale_in 1600 1200 True"], "webp"),
        ],
        "default": "1x",
    },
    "picture_formats": {
        "type": "picture",
        "sources": [
            {
                "name": "webp-src",
                "output-format": "webp",
                "srcset": [
                    ("640w", ["scale_in 640 480 True"]),
                    ("1024w", ["scale_in 1024 768 True"]),
                ],
            },
            {
                "name": "avif-src",
                "output-format": "avif",
                "srcset": [
                    ("640w", ["scale_in 640 480 True"]),
                ],
            },
            {
                "name": "orig-src",
                "srcset": [
                    ("1x", ["crop 100 100 200 200"], "original"),
                ],
            },
        ],
        "default": ("webp-src", "640w", "webp"),
    },
}


# Expected file extensions per transform and source extension.
COMPLEX_FORMAT_EXPECTED_EXTENSIONS = {
    "short_webp": {
        ".png": {".webp"},
        ".jpg": {".webp"},
    },
    "resp_top_webp": {
        ".png": {".webp"},
        ".jpg": {".webp"},
    },
    "resp_no_top": {
        ".png": {".png", ".webp"},
        ".jpg": {".jpg", ".webp"},
    },
    "resp_per_entry_mixed": {
        ".png": {".png", ".webp", ".avif"},
        ".jpg": {".jpg", ".webp", ".avif"},
    },
    "resp_custom_default_jpg": {
        ".png": {".png", ".jpg"},
        ".jpg": {".jpg"},
    },
    "resp_mixed_top_and_entry": {
        ".png": {".jpg", ".webp"},
        ".jpg": {".jpg", ".webp"},
    },
    "picture_formats": {
        ".png": {".png"},
        ".jpg": {".jpg"},
    },
}


class TestComplexFormatTransforms:
    """Test complex format transforms of file format conversions."""

    @pytest.mark.parametrize("transform_id", COMPLEX_FORMAT_TRANSFORMS.keys())
    @pytest.mark.parametrize(
        "image_path", TRANSFORM_TEST_IMAGES + FORMAT_TEST_IMAGES_JPG
    )
    def test_complex_format_transforms(self, tmp_path, transform_id, image_path):
        """Test complex format transforms generate correct output extensions.

        This test verifies that the generated image URLs have the expected
        image format extensions based on the transform configuration, including
        handling of default entries and per-entry format specifications, but
        excluding verification of the actual image content or format.
        """
        settings = get_settings(
            IMAGE_PROCESS=COMPLEX_FORMAT_TRANSFORMS, IMAGE_PROCESS_DIR="transformderivs"
        )

        image_src = f"/tmp/{image_path.name}"
        tag = f'<img class="image-process-{transform_id}" src="{image_src}"/>'

        result = harvest_images_in_fragment(tag, settings)
        soup = BeautifulSoup(result, "html.parser")
        urls = self._extract_urls(soup)

        assert len(urls) > 0, f"No URLs generated for {transform_id}"

        # find the expected extension from the transform_id and source_ext in
        # the COMPLEX_FORMAT_EXPECTED_EXTENSIONS dict.
        source_ext = image_path.suffix.lower()
        expected_exts = COMPLEX_FORMAT_EXPECTED_EXTENSIONS[transform_id][source_ext]
        for url in urls:
            ext = Path(url).suffix.lower()
            assert ext in expected_exts, (
                f"Extension mismatch for {transform_id} with {image_path.name}: "
                f"expected one of {expected_exts}, got {ext} in URL {url}"
            )

    def _extract_urls(self, soup):
        """Extract all image URLs from parsed HTML soup."""
        urls = []
        if soup.img.get("src"):
            urls.append(soup.img["src"])
        if soup.img.get("srcset"):
            for item in soup.img["srcset"].split(","):
                parts = item.strip().split()
                if parts:
                    urls.append(parts[0])
        for source in soup.find_all("source"):
            if source.get("srcset"):
                for item in source["srcset"].split(","):
                    parts = item.strip().split()
                    if parts:
                        urls.append(parts[0])
        return urls


PICTURE_DEFAULT_FORMAT_FALLBACK = {
    "pic_default_fmt_fallback": {
        "type": "picture",
        "sources": [
            {
                "name": "main",
                "output-format": "webp",
                "srcset": [
                    ("640w", ["scale_in 640 480 True"]),
                ],
            },
        ],
        "default": ("main", ["scale_in 500 500 True"]),
    },
    "pic_default_fmt_fallback_div": {
        "type": "picture",
        "sources": [
            {
                "name": "main",
                "output-format": "webp",
                "srcset": [
                    ("640w", ["scale_in 640 480 True"]),
                ],
            },
        ],
        "default": ("main", ["scale_in 500 500 True"]),
    },
}


@pytest.mark.parametrize("transform_id", ["pic_default_fmt_fallback"])
def test_picture_default_falls_back_to_source_format_when_using_ops_list(
    mocker, transform_id
):
    """Picture default (source_name, ops_list) must fall back to source output-format.

    When default is a 2-tuple of (source_name, ops_list) and the source has
    output-format set (e.g. "webp"), get_target_format(ops_list) returns None
    because a plain ops list carries no format info. Without a fallback to
    the source's output-format, the default image silently keeps its original
    extension instead of being transcoded.

    Regression test for the bug at image_process.py:~820 (process_picture).
    """
    process = mocker.patch("pelican.plugins.image_process.image_process.process_image")
    process.return_value = (512, 384)

    settings = get_settings(
        IMAGE_PROCESS=PICTURE_DEFAULT_FORMAT_FALLBACK,
        IMAGE_PROCESS_DIR="derivs",
    )

    tag = (
        "<picture>"
        '<source class="main" src="/images/pelican.jpg"/>'
        '<img class="image-process-pic_default_fmt_fallback" '
        'src="/images/pelican.jpg"/>'
        "</picture>"
    )

    result = harvest_images_in_fragment(tag, settings)
    soup = BeautifulSoup(result, "html.parser")

    img_src = soup.img["src"]
    assert img_src.endswith(".webp"), (
        f"Expected default img src to end with .webp "
        f"(source has output-format: webp), got: {img_src}"
    )


@pytest.mark.parametrize("transform_id", ["pic_default_fmt_fallback_div"])
def test_div_picture_default_falls_back_to_source_format_when_using_ops_list(
    mocker, transform_id
):
    """Same as above, but for the div-to-picture code path (convert_div_to_picture_tag).

    Regression test for the bug at image_process.py:~685 (convert_div_to_picture_tag).
    """
    process = mocker.patch("pelican.plugins.image_process.image_process.process_image")
    process.return_value = (512, 384)

    settings = get_settings(
        IMAGE_PROCESS=PICTURE_DEFAULT_FORMAT_FALLBACK,
        IMAGE_PROCESS_DIR="derivs",
    )

    tag = (
        '<div class="figure">'
        '<img alt="pelican" class="image-process-pic_default_fmt_fallback_div" '
        'src="/images/pelican.jpg"/>'
        '<p class="caption">A pelican</p>'
        '<div class="legend">'
        '<img alt="Other view" class="image-process main" '
        'src="/images/pelican-closeup.jpg"/>'
        "</div>"
        "</div>"
    )

    result = harvest_images_in_fragment(tag, settings)
    soup = BeautifulSoup(result, "html.parser")

    img_src = soup.img["src"]
    assert img_src.endswith(".webp"), (
        f"Expected default img src to end with .webp "
        f"(source has output-format: webp), got: {img_src}"
    )


@pytest.mark.parametrize("transform_id, transform_config", FORMAT_TRANSFORMS.items())
@pytest.mark.parametrize("image_path", TRANSFORM_TEST_IMAGES)
def test_format_conversion(tmp_path, transform_id, transform_config, image_path):
    """Test format conversion (WebP, AVIF) with binary match vs pre-rendered images."""
    settings = get_settings()

    image_name = image_path.name
    target_format = transform_config["output-format"]
    expected_filename = get_target_filename(image_name, target_format)
    destination_path = tmp_path.joinpath(transform_id, expected_filename)
    expected_path = TRANSFORM_RESULTS.joinpath(transform_id, expected_filename)

    process_image(
        (str(image_path), str(destination_path), transform_config["ops"]), settings
    )

    transformed = Image.open(destination_path)
    expected = Image.open(expected_path)

    assert transformed.size == expected.size
    assert transformed.format.upper() == target_format.upper()
    assert expected.format.upper() == target_format.upper()

    if transformed.mode == "RGB":
        for _, (transformed_pixel, expected_pixel) in enumerate(
            zip(transformed.getdata(), expected.getdata(), strict=False)
        ):
            assert abs(transformed_pixel[0] - expected_pixel[0]) <= 1
            assert abs(transformed_pixel[1] - expected_pixel[1]) <= 1
            assert abs(transformed_pixel[2] - expected_pixel[2]) <= 1
    elif transformed.mode == "RGBA":
        for _, (transformed_pixel, expected_pixel) in enumerate(
            zip(transformed.getdata(), expected.getdata(), strict=False)
        ):
            assert abs(transformed_pixel[0] - expected_pixel[0]) <= 1
            assert abs(transformed_pixel[1] - expected_pixel[1]) <= 1
            assert abs(transformed_pixel[2] - expected_pixel[2]) <= 1
            assert abs(transformed_pixel[3] - expected_pixel[3]) <= 1
    elif transformed.mode == "L":
        for _, (transformed_pixel, expected_pixel) in enumerate(
            zip(transformed.getdata(), expected.getdata(), strict=False)
        ):
            assert abs(transformed_pixel - expected_pixel) <= 1
    else:
        raise ValueError(f"Unsupported image mode: {transformed.mode}")


@pytest.mark.parametrize("image_path", FILE_FORMAT_TEST_IMAGES)
def test_image_formats(tmp_path, image_path):
    """Test that we can process images in various formats."""
    settings = get_settings()

    output_ext = image_path.suffix.lower()
    destination_path = tmp_path.joinpath(f"processed.{output_ext}")

    process_image((str(image_path), str(destination_path), []), settings)

    original = Image.open(image_path)
    transformed = Image.open(destination_path)

    assert transformed.size == original.size


@pytest.mark.parametrize(
    "orig_src, orig_img, new_src, new_img",
    [
        (
            "/tmp/test.jpg",
            "tmp/test.jpg",
            "/tmp/derivatives/crop/test.jpg",
            "tmp/derivatives/crop/test.jpg",
        ),
        (
            "../tmp/test.jpg",
            "../tmp/test.jpg",
            "../tmp/derivatives/crop/test.jpg",
            "../tmp/derivatives/crop/test.jpg",
        ),
        (
            "http://xxx/tmp/test.jpg",
            "tmp/test.jpg",
            "http://xxx/tmp/derivatives/crop/test.jpg",
            "tmp/derivatives/crop/test.jpg",
        ),
    ],
)
def test_path_normalization(mocker, orig_src, orig_img, new_src, new_img):
    # Silence image transforms.
    process = mocker.patch("pelican.plugins.image_process.image_process.process_image")

    settings = get_settings(IMAGE_PROCESS_DIR="derivatives")

    img_tag_orig = (
        f'<img class="test image-process image-process-crop test2" src="{orig_src}"/>'
    )

    img_tag_processed = harvest_images_in_fragment(img_tag_orig, settings)

    soup = BeautifulSoup(img_tag_processed, "html.parser")
    assert soup.img["src"] == new_src

    process.assert_called_once_with(
        (
            os.path.join(settings["PATH"], orig_img),
            os.path.join(settings["OUTPUT_PATH"], new_img),
            SINGLE_TRANSFORMS["crop"],
        ),
        settings,
    )


COMPLEX_TRANSFORMS = {
    "thumb": ["crop 0 0 50% 50%", "scale_out 150 150", "crop 0 0 150 150"],
    "article-image": {"type": "image", "ops": ["scale_in 300 300"]},
    "crisp": {
        "type": "responsive-image",
        "srcset": [
            ("1x", ["scale_in 800 600 True"]),
            ("2x", ["scale_in 1600 1200 True"]),
            ("4x", ["scale_in 3200 2400 True"]),
        ],
        "default": "1x",
    },
    "crisp2": {
        "type": "responsive-image",
        "srcset": [
            ("1x", ["scale_in 800 600 True"]),
            ("2x", ["scale_in 1600 1200 True"]),
            ("4x", ["scale_in 3200 2400 True"]),
        ],
        "default": ["scale_in 400 300 True"],
    },
    "large-photo": {
        "type": "responsive-image",
        "sizes": (
            "(min-width: 1200px) 800px, "
            "(min-width: 992px) 650px, "
            "(min-width: 768px) 718px, "
            "100vw"
        ),
        "srcset": [
            ("600w", ["scale_in 600 450 True"]),
            ("800w", ["scale_in 800 600 True"]),
            ("1600w", ["scale_in 1600 1200 True"]),
        ],
        "default": "800w",
    },
    "pict": {
        "type": "picture",
        "sources": [
            {
                "name": "default",
                "media": "(min-width: 640px)",
                "srcset": [
                    ("640w", ["scale_in 640 480 True"]),
                    ("1024w", ["scale_in 1024 683 True"]),
                    ("1600w", ["scale_in 1600 1200 True"]),
                ],
                "sizes": "100vw",
            },
            {
                "name": "source-1",
                "srcset": [
                    ("1x", ["crop 100 100 200 200"]),
                    ("2x", ["crop 100 100 300 300"]),
                ],
            },
        ],
        "default": ("default", "640w"),
    },
    "pict2": {
        "type": "picture",
        "sources": [
            {
                "name": "default",
                "media": "(min-width: 640px)",
                "srcset": [
                    ("640w", ["scale_in 640 480 True"]),
                    ("1024w", ["scale_in 1024 683 True"]),
                    ("1600w", ["scale_in 1600 1200 True"]),
                ],
                "sizes": "100vw",
            },
            {
                "name": "source-2",
                "srcset": [
                    ("1x", ["crop 100 100 200 200"]),
                    ("2x", ["crop 100 100 300 300"]),
                ],
            },
        ],
        "default": ("source-2", ["scale_in 800 600 True"]),
    },
}


def mock_process_image_size(image, settings):
    """Mock process_image(), pretending derivatives have their declared width."""
    descriptor = Path(image[1]).parent.name
    if descriptor.endswith("w") and descriptor[:-1].isdigit():
        return int(descriptor[:-1]), 384
    return 512, 384


@pytest.mark.parametrize(
    "condition, image_size, seen_widths, expected, expected_seen",
    [
        # Density descriptors are left untouched.
        ("2x", (100, 100), set(), "2x", set()),
        # Image could not be processed: keep declared descriptor.
        ("800w", None, set(), "800w", set()),
        # Image is (at least) as wide as declared.
        ("800w", (800, 600), set(), "800w", {800}),
        ("800w", (900, 600), set(), "800w", {800}),
        # Image is narrower than declared: use the actual width.
        ("2000w", (1500, 1000), {1000}, "1500w", {1000, 1500}),
        # Image is narrower than declared and that width is already used.
        ("3000w", (1500, 1000), {1000, 1500}, None, {1000, 1500}),
    ],
)
def test_get_srcset_descriptor(
    condition, image_size, seen_widths, expected, expected_seen
):
    assert get_srcset_descriptor(condition, image_size, seen_widths) == expected
    assert seen_widths == expected_seen


def test_srcset_does_not_advertise_upscaled_widths(tmp_path):
    """Entries wider than the source image are not advertised in srcset.

    Related to issue #53 https://github.com/pelican-plugins/image-process/issues/53
    """
    settings = get_settings(
        PATH=TEST_DATA,
        OUTPUT_PATH=tmp_path,
        IMAGE_PROCESS={
            "large": {
                "type": "responsive-image",
                "srcset": [
                    ("600w", ["scale_out 600 1 False"]),
                    ("1000w", ["scale_out 1000 1 False"]),
                    ("2000w", ["scale_out 2000 1 False"]),
                    ("3000w", ["scale_out 3000 1 False"]),
                ],
                "default": "1000w",
            },
        },
        IMAGE_PROCESS_DIR="derivs",
    )

    # pelican-bird.jpg is 1024px wide.
    tag = '<img class="image-process-large" src="/pelican-bird.jpg"/>'
    soup = BeautifulSoup(harvest_images_in_fragment(tag, settings), "html.parser")

    assert soup.img["srcset"] == (
        "/derivs/large/600w/pelican-bird.jpg 600w, "
        "/derivs/large/1000w/pelican-bird.jpg 1000w, "
        "/derivs/large/2000w/pelican-bird.jpg 1024w"
    )


def test_picture_srcset_does_not_advertise_upscaled_widths(mocker):
    """Entries wider than the source image are not advertised in <source>."""
    process = mocker.patch("pelican.plugins.image_process.image_process.process_image")
    # The source image is 1024px wide; scaled derivatives cannot be wider.
    process.side_effect = lambda image, settings: (
        min(mock_process_image_size(image, settings)[0], 1024),
        768,
    )

    settings = get_settings(
        IMAGE_PROCESS=COMPLEX_TRANSFORMS, IMAGE_PROCESS_DIR="derivs"
    )
    tag = (
        '<picture><source class="source-1" src="/images/pelican-closeup.jpg"/>'
        '<img class="image-process-pict" src="/images/pelican.jpg"/></picture>'
    )
    soup = BeautifulSoup(harvest_images_in_fragment(tag, settings), "html.parser")

    assert soup.find("source")["srcset"] == (
        "/images/derivs/pict/default/640w/pelican.jpg 640w, "
        "/images/derivs/pict/default/1024w/pelican.jpg 1024w"
    )


@pytest.mark.parametrize(
    "orig_tag, new_tag, call_args",
    [
        (
            '<img class="image-process-thumb" src="/tmp/test.jpg"/>',
            # Mock height and width added after processing.
            '<img class="image-process-thumb" height="384" '
            'src="/tmp/derivs/thumb/test.jpg" width="512"/>',
            [
                (
                    "tmp/test.jpg",
                    "tmp/derivs/thumb/test.jpg",
                    ["crop 0 0 50% 50%", "scale_out 150 150", "crop 0 0 150 150"],
                ),
            ],
        ),
        (
            '<img class="image-process-article-image" height="420" '
            'src="/tmp/test.jpg" width="4242"/>',
            # Pre-existing height and width unchanged after processing.
            '<img class="image-process-article-image" height="420" '
            'src="/tmp/derivs/article-image/test.jpg" width="4242"/>',
            [
                (
                    "tmp/test.jpg",
                    "tmp/derivs/article-image/test.jpg",
                    ["scale_in 300 300"],
                ),
            ],
        ),
        (
            '<img class="image-process-crisp" src="/tmp/test.jpg" />',
            '<img class="image-process-crisp" src="/tmp/derivs/crisp/1x/test.jpg" '
            'srcset="/tmp/derivs/crisp/1x/test.jpg 1x, '
            "/tmp/derivs/crisp/2x/test.jpg 2x, "
            '/tmp/derivs/crisp/4x/test.jpg 4x"/>',
            [
                (
                    "tmp/test.jpg",
                    "tmp/derivs/crisp/1x/test.jpg",
                    ["scale_in 800 600 True"],
                ),
                (
                    "tmp/test.jpg",
                    "tmp/derivs/crisp/2x/test.jpg",
                    ["scale_in 1600 1200 True"],
                ),
                (
                    "tmp/test.jpg",
                    "tmp/derivs/crisp/4x/test.jpg",
                    ["scale_in 3200 2400 True"],
                ),
            ],
        ),
        (
            '<img class="image-process-crisp2" src="/tmp/test.jpg" />',
            '<img class="image-process-crisp2" '
            'src="/tmp/derivs/crisp2/default/test.jpg" '
            'srcset="/tmp/derivs/crisp2/1x/test.jpg 1x, '
            "/tmp/derivs/crisp2/2x/test.jpg 2x, "
            '/tmp/derivs/crisp2/4x/test.jpg 4x"/>',
            # default must be first, because the process execute it first
            [
                (
                    "tmp/test.jpg",
                    "tmp/derivs/crisp2/default/test.jpg",
                    ["scale_in 400 300 True"],
                ),
                (
                    "tmp/test.jpg",
                    "tmp/derivs/crisp2/1x/test.jpg",
                    ["scale_in 800 600 True"],
                ),
                (
                    "tmp/test.jpg",
                    "tmp/derivs/crisp2/2x/test.jpg",
                    ["scale_in 1600 1200 True"],
                ),
                (
                    "tmp/test.jpg",
                    "tmp/derivs/crisp2/4x/test.jpg",
                    ["scale_in 3200 2400 True"],
                ),
            ],
        ),
        (
            '<img class="image-process-large-photo" src="/tmp/test.jpg" />',
            '<img class="image-process-large-photo" '
            'sizes="(min-width: 1200px) 800px, (min-width: 992px) 650px, '
            '(min-width: 768px) 718px, 100vw" src="/tmp/derivs/large-photo/'
            '800w/test.jpg" '
            'srcset="/tmp/derivs/large-photo/600w/test.jpg 600w, '
            "/tmp/derivs/large-photo/800w/test.jpg 800w, "
            '/tmp/derivs/large-photo/1600w/test.jpg 1600w"/>',
            [
                (
                    "tmp/test.jpg",
                    "tmp/derivs/large-photo/600w/test.jpg",
                    ["scale_in 600 450 True"],
                ),
                (
                    "tmp/test.jpg",
                    "tmp/derivs/large-photo/800w/test.jpg",
                    ["scale_in 800 600 True"],
                ),
                (
                    "tmp/test.jpg",
                    "tmp/derivs/large-photo/1600w/test.jpg",
                    ["scale_in 1600 1200 True"],
                ),
            ],
        ),
        (
            '<picture><source class="source-1" '
            'src="/images/pelican-closeup.jpg"/><img '
            'class="image-process-pict" src="/images/pelican.jpg"/>'
            "</picture>",
            '<picture><source media="(min-width: 640px)" sizes="100vw" '
            'srcset="/images/derivs/pict/default/640w/pelican.jpg 640w, '
            "/images/derivs/pict/default/1024w/pelican.jpg 1024w, "
            '/images/derivs/pict/default/1600w/pelican.jpg 1600w"/>'
            '<source srcset="/images/derivs/pict/source-1/1x/'
            "pelican-closeup.jpg 1x, /images/derivs/pict/source-1/2x/"
            'pelican-closeup.jpg 2x"/><img '
            'class="image-process-pict" '
            'src="/images/derivs/pict/default/640w/pelican.jpg"/>'
            "</picture>",
            [
                (
                    "images/pelican.jpg",
                    "images/derivs/pict/default/640w/pelican.jpg",
                    ["scale_in 640 480 True"],
                ),
                (
                    "images/pelican.jpg",
                    "images/derivs/pict/default/1024w/pelican.jpg",
                    ["scale_in 1024 683 True"],
                ),
                (
                    "images/pelican.jpg",
                    "images/derivs/pict/default/1600w/pelican.jpg",
                    ["scale_in 1600 1200 True"],
                ),
                (
                    "images/pelican-closeup.jpg",
                    "images/derivs/pict/source-1/1x/pelican-closeup.jpg",
                    ["crop 100 100 200 200"],
                ),
                (
                    "images/pelican-closeup.jpg",
                    "images/derivs/pict/source-1/2x/pelican-closeup.jpg",
                    ["crop 100 100 300 300"],
                ),
            ],
        ),
        (
            '<div class="figure"><img alt="Pelican" class="image-process'
            '-pict2" src="/images/pelican.jpg" /> <p class="caption">'
            'A nice pelican</p> <div class="legend"> <img alt="Other view of '
            'pelican" class="image-process source-2" src="/images/'
            'pelican-closeup.jpg" /></div></div>',
            '<div class="figure"><picture><source media="(min-width: 640px)" '
            'sizes="100vw" srcset="/images/derivs/pict2/default/640w/pelican'
            ".jpg 640w, /images/derivs/pict2/default/1024w/pelican.jpg 1024w,"
            ' /images/derivs/pict2/default/1600w/pelican.jpg 1600w"/>'
            '<source srcset="/images/derivs/pict2/source-2/1x/pelican-closeup'
            ".jpg 1x, /images/derivs/pict2/source-2/2x/pelican-closeup.jpg "
            '2x"/><img alt="Pelican" class="image-process-pict2" '
            'src="/images/derivs/pict2/source-2/default/pelican-closeup.jpg"'
            '/></picture> <p class="caption">A nice pelican</p> <div '
            'class="legend"> </div></div>',
            [
                # Default calls first.
                (
                    "images/pelican-closeup.jpg",
                    "images/derivs/pict2/source-2/default/pelican-closeup.jpg",
                    ["scale_in 800 600 True"],
                ),
                (
                    "images/pelican.jpg",
                    "images/derivs/pict2/default/640w/pelican.jpg",
                    ["scale_in 640 480 True"],
                ),
                # Then images in processing order.
                (
                    "images/pelican.jpg",
                    "images/derivs/pict2/default/1024w/pelican.jpg",
                    ["scale_in 1024 683 True"],
                ),
                (
                    "images/pelican.jpg",
                    "images/derivs/pict2/default/1600w/pelican.jpg",
                    ["scale_in 1600 1200 True"],
                ),
                (
                    "images/pelican-closeup.jpg",
                    "images/derivs/pict2/source-2/1x/pelican-closeup.jpg",
                    ["crop 100 100 200 200"],
                ),
                (
                    "images/pelican-closeup.jpg",
                    "images/derivs/pict2/source-2/2x/pelican-closeup.jpg",
                    ["crop 100 100 300 300"],
                ),
            ],
        ),
    ],
)
def test_html_and_pictures_generation(mocker, orig_tag, new_tag, call_args):
    """Tests that the generated html is as expected and the images are processed."""
    process = mocker.patch("pelican.plugins.image_process.image_process.process_image")
    process.side_effect = mock_process_image_size

    settings = get_settings(
        IMAGE_PROCESS=COMPLEX_TRANSFORMS, IMAGE_PROCESS_DIR="derivs"
    )

    assert harvest_images_in_fragment(orig_tag, settings) == new_tag

    # Check that process_image was called with the expected arguments
    # and in the expecter order.
    for i, (orig_img, new_img, transform_params) in enumerate(call_args):
        assert process.mock_calls[i] == mocker.call(
            (
                os.path.join(settings["PATH"], orig_img),
                os.path.join(settings["OUTPUT_PATH"], new_img),
                transform_params,
            ),
            settings,
        )


@pytest.mark.parametrize(
    "orig_tag, new_tag",
    [
        # <img/> src attribute with no quotes, spaces or commas.
        (
            '<img class="image-process-thumb" src="/tmp/my&amp;_dir/my!_test.jpg" />',
            '<img class="image-process-thumb" height="384" '
            'src="/tmp/my&amp;_dir/derivs/thumb/my!_test.jpg" width="512"/>',
        ),
        # <img/> src attribute with double quotes, spaces and commas.
        (
            '<img class="image-process-thumb" '
            'src="/tmp/my,&quot; dir/my &#34;test,.jpg" />',
            '<img class="image-process-thumb" height="384" '
            "src='/tmp/my,\" dir/derivs/thumb/my \"test,.jpg' "
            'width="512"/>',
        ),
        # <img/> src attribute with single and double quotes, spaces and commas.
        (
            '<img class="image-process-thumb" '
            'src="/tmp/m\'y,&quot; dir/my &#34;test,.jpg" />',
            '<img class="image-process-thumb" height="384" '
            'src="/tmp/m\'y,&quot; dir/derivs/thumb/my &quot;test,.jpg" width="512"/>',
        ),
        # <img/> srcset attribute with no quotes, spaces or commas.
        (
            '<img class="image-process-crisp" src="/tmp/my&amp;_dir/my!_test.jpg" />',
            '<img class="image-process-crisp" '
            'src="/tmp/my&amp;_dir/derivs/crisp/1x/my!_test.jpg" '
            'srcset="/tmp/my&amp;_dir/derivs/crisp/1x/my!_test.jpg 1x, '
            "/tmp/my&amp;_dir/derivs/crisp/2x/my!_test.jpg 2x, "
            '/tmp/my&amp;_dir/derivs/crisp/4x/my!_test.jpg 4x"/>',
        ),
        # <img/> srcset attribute with double quotes, spaces and commas.
        (
            '<img class="image-process-crisp" '
            'src="/tmp/my,&quot; dir/my &#34;test,.jpg" />',
            '<img class="image-process-crisp" '
            "src='/tmp/my,\" dir/derivs/crisp/1x/my \"test,.jpg' "
            'srcset="/tmp/my%2C%22%20dir/derivs/crisp/1x/my%20%22test%2C.jpg 1x, '
            "/tmp/my%2C%22%20dir/derivs/crisp/2x/my%20%22test%2C.jpg 2x, "
            '/tmp/my%2C%22%20dir/derivs/crisp/4x/my%20%22test%2C.jpg 4x"/>',
        ),
        # <img/> srcset attribute with single and double quotes, spaces and commas.
        (
            '<img class="image-process-crisp" '
            'src="/tmp/m\'y,&quot; dir/my &#34;test,.jpg" />',
            '<img class="image-process-crisp" '
            'src="/tmp/m\'y,&quot; dir/derivs/crisp/1x/my &quot;test,.jpg" '
            'srcset="/tmp/m%27y%2C%22%20dir/derivs/crisp/1x/my%20%22test%2C.jpg 1x, '
            "/tmp/m%27y%2C%22%20dir/derivs/crisp/2x/my%20%22test%2C.jpg 2x, "
            '/tmp/m%27y%2C%22%20dir/derivs/crisp/4x/my%20%22test%2C.jpg 4x"/>',
        ),
        # <picture/> src and srcset attributes with no quotes, spaces or commas.
        (
            '<picture><source class="source-1" '
            'src="/my&amp;_dir/my!_pelican-closeup.jpg"/><img '
            'class="image-process-pict" src="/my&amp;_dir/my!_pelican.jpg"/>'
            "</picture>",
            '<picture><source media="(min-width: 640px)" sizes="100vw" '
            'srcset="/my&amp;_dir/derivs/pict/default/640w/'
            "my!_pelican.jpg 640w, "
            "/my&amp;_dir/derivs/pict/default/1024w/my!_pelican.jpg 1024w, "
            '/my&amp;_dir/derivs/pict/default/1600w/my!_pelican.jpg 1600w"/>'
            '<source srcset="/my&amp;_dir/derivs/pict/source-1/1x/'
            "my!_pelican-closeup.jpg 1x, "
            "/my&amp;_dir/derivs/pict/source-1/2x/"
            'my!_pelican-closeup.jpg 2x"/><img '
            'class="image-process-pict" '
            'src="/my&amp;_dir/derivs/pict/default/640w/my!_pelican.jpg"/>'
            "</picture>",
        ),
        # <picture/> src and srcset attributes with double quotes, spaces and commas.
        (
            '<picture><source class="source-1" '
            'src="/my,&quot; dir/my &#34;pelican-closeup,.jpg"/><img '
            'class="image-process-pict" src="/my,&quot; dir/my &#34;pelican,.jpg"/>'
            "</picture>",
            '<picture><source media="(min-width: 640px)" sizes="100vw" '
            'srcset="/my%2C%22%20dir/derivs/pict/default/640w/'
            "my%20%22pelican%2C.jpg 640w, "
            "/my%2C%22%20dir/derivs/pict/default/1024w/my%20%22pelican%2C.jpg 1024w, "
            '/my%2C%22%20dir/derivs/pict/default/1600w/my%20%22pelican%2C.jpg 1600w"/>'
            '<source srcset="/my%2C%22%20dir/derivs/pict/source-1/1x/'
            "my%20%22pelican-closeup%2C.jpg 1x, "
            "/my%2C%22%20dir/derivs/pict/source-1/2x/"
            'my%20%22pelican-closeup%2C.jpg 2x"/><img '
            'class="image-process-pict" '
            "src='/my,\" dir/derivs/pict/default/640w/my \"pelican,.jpg'/>"
            "</picture>",
        ),
        # <picture/> src and srcset attributes
        # with single and double quotes, spaces and commas.
        (
            '<picture><source class="source-1" '
            'src="/m\'y,&quot; dir/my &#34;pelican-closeup,.jpg"/><img '
            'class="image-process-pict" src="/m\'y,&quot; dir/my &#34;pelican,.jpg"/>'
            "</picture>",
            '<picture><source media="(min-width: 640px)" sizes="100vw" '
            'srcset="/m%27y%2C%22%20dir/derivs/pict/default/640w/'
            "my%20%22pelican%2C.jpg 640w, "
            "/m%27y%2C%22%20dir/derivs/pict/default/1024w/"
            "my%20%22pelican%2C.jpg 1024w, "
            "/m%27y%2C%22%20dir/derivs/pict/default/1600w/"
            'my%20%22pelican%2C.jpg 1600w"/>'
            '<source srcset="/m%27y%2C%22%20dir/derivs/pict/source-1/1x/'
            "my%20%22pelican-closeup%2C.jpg 1x, "
            "/m%27y%2C%22%20dir/derivs/pict/source-1/2x/"
            'my%20%22pelican-closeup%2C.jpg 2x"/><img '
            'class="image-process-pict" '
            'src="/m\'y,&quot; dir/derivs/pict/default/640w/my &quot;pelican,.jpg"/>'
            "</picture>",
        ),
    ],
)
def test_special_chars_in_image_path_are_handled_properly(mocker, orig_tag, new_tag):
    """Tests that special characters in image paths are handled properly.

    For the src attribute, single or double quotes may need to be escaped,
    according to the quotation mark used to enclose the attribute value.

    For the srcset attribute, in addition to quotes, spaces and commas
    need to be url-encoded.

    Related to issue #78 https://github.com/pelican-plugins/image-process/issues/78
    """
    process = mocker.patch("pelican.plugins.image_process.image_process.process_image")
    process.side_effect = mock_process_image_size

    settings = get_settings(
        IMAGE_PROCESS=COMPLEX_TRANSFORMS, IMAGE_PROCESS_DIR="derivs"
    )

    assert harvest_images_in_fragment(orig_tag, settings) == new_tag


def process_image_mock_exif_tool_started(image, settings):
    assert ExifTool._instance is not None


def process_image_mock_exif_tool_not_started(image, settings):
    assert ExifTool._instance is None


@pytest.mark.parametrize("copy_tags", [True, False])
def test_exiftool_process_is_started_only_when_necessary(mocker, copy_tags):
    if shutil.which("exiftool") is None:
        warnings.warn(
            "EXIF tags copying will not be tested because the exiftool program could "
            "not be found. Please install exiftool and make sure it is in your path.",
            stacklevel=2,
        )
        return

    if copy_tags:
        mocker.patch(
            "pelican.plugins.image_process.image_process.process_image",
            process_image_mock_exif_tool_started,
        )
    else:
        mocker.patch(
            "pelican.plugins.image_process.image_process.process_image",
            process_image_mock_exif_tool_not_started,
        )

    settings = get_settings(
        IMAGE_PROCESS_COPY_EXIF_TAGS=copy_tags,
        IMAGE_PROCESS=COMPLEX_TRANSFORMS,
        IMAGE_PROCESS_DIR="derivs",
    )

    harvest_images_in_fragment(
        '<img class="image-process-thumb" src="/tmp/test.jpg" />', settings
    )


@pytest.mark.parametrize("image_path", EXIF_TEST_IMAGES)
@pytest.mark.parametrize("copy_tags", [True, False])
def test_copy_exif_tags(tmp_path, image_path, copy_tags):
    if shutil.which("exiftool") is None:
        warnings.warn(
            "EXIF tags copying will not be tested because the exiftool program could "
            "not be found. Please install exiftool and make sure it is in your path.",
            stacklevel=2,
        )
        return

    # A few EXIF tags to test for.
    exif_tags = ["Artist", "Creator", "Title", "Description", "Subject", "Rating"]

    size_tags = [
        "ExifImageWidth",
        "ExifImageHeight",
        "ImageWidth",
        "ImageHeight",
    ]

    settings = get_settings(IMAGE_PROCESS_COPY_EXIF_TAGS=copy_tags)

    # Use a transform that changes image dimensions.
    transform_id = "scale_in"
    transform_params = ["scale_in 200 250 False"]
    image_name = image_path.name
    destination_path = tmp_path.joinpath(transform_id, image_name)

    expected_results = subprocess.run(
        ["exiftool", "-json", image_path], stdout=subprocess.PIPE, check=False
    )
    expected_tags = json.loads(expected_results.stdout)[0]
    for tag in exif_tags + size_tags:
        assert tag in expected_tags

    assert "ExifImageWidth" in expected_tags
    assert "ExifImageHeight" in expected_tags
    assert expected_tags["ExifImageWidth"] == expected_tags["ImageWidth"]
    assert expected_tags["ExifImageHeight"] == expected_tags["ImageHeight"]

    if copy_tags:
        ExifTool.start_exiftool()
    process_image((str(image_path), str(destination_path), transform_params), settings)
    if copy_tags:
        ExifTool.stop_exiftool()

    actual_results = subprocess.run(
        ["exiftool", "-json", destination_path], stdout=subprocess.PIPE, check=False
    )

    assert actual_results.returncode == 0

    actual_tags = json.loads(actual_results.stdout)[0]
    for tag in exif_tags + size_tags:
        if copy_tags:
            assert tag in actual_tags
        else:
            assert tag in {"ImageWidth", "ImageHeight"} or tag not in actual_tags

    if copy_tags:
        for tag in exif_tags:
            assert expected_tags[tag] == actual_tags[tag]

        # Dimensions should differ due to the transform.
        assert expected_tags["ExifImageWidth"] != actual_tags["ExifImageWidth"]
        assert expected_tags["ImageWidth"] != actual_tags["ImageWidth"]
        assert expected_tags["ExifImageHeight"] != actual_tags["ExifImageHeight"]
        assert expected_tags["ImageHeight"] != actual_tags["ImageHeight"]

        # Check that the exif size tags are equal in the real size tags.
        assert actual_tags["ExifImageWidth"] == actual_tags["ImageWidth"]
        assert actual_tags["ExifImageHeight"] == actual_tags["ImageHeight"]


@pytest.mark.parametrize("image_path", NOEXIF_TEST_IMAGES)
def test_copy_exif_tags_does_not_add_exif_dims_tags(tmp_path, image_path):
    if shutil.which("exiftool") is None:
        warnings.warn(
            "EXIF tags copying will not be tested because the exiftool program could "
            "not be found. Please install exiftool and make sure it is in your path.",
            stacklevel=2,
        )
        return

    settings = get_settings(IMAGE_PROCESS_COPY_EXIF_TAGS=True)

    transform_id = "scale_in"
    transform_params = ["scale_in 200 250 False"]
    image_name = image_path.name
    destination_path = tmp_path.joinpath(transform_id, image_name)

    expected_results = subprocess.run(
        ["exiftool", "-json", image_path], stdout=subprocess.PIPE, check=False
    )
    expected_tags = json.loads(expected_results.stdout)[0]

    # We want to verify that dimension tags are not added
    # if they are not initially present.
    assert "ExifImageWidth" not in expected_tags
    assert "ExifImageHeight" not in expected_tags

    ExifTool.start_exiftool()
    process_image((str(image_path), str(destination_path), transform_params), settings)
    ExifTool.stop_exiftool()

    actual_results = subprocess.run(
        ["exiftool", "-json", destination_path], stdout=subprocess.PIPE, check=False
    )

    assert actual_results.returncode == 0

    actual_tags = json.loads(actual_results.stdout)[0]

    assert "ExifImageWidth" not in actual_tags
    assert "ExifImageHeight" not in actual_tags


@pytest.mark.parametrize("image_path", EXIF_ORIENTATION_TEST_IMAGES)
@pytest.mark.parametrize("copy_tags", [True, False])
def test_exif_orientation(tmp_path, image_path, copy_tags):
    original_path = TEST_DATA.joinpath("pelican-bird.png")
    original = Image.open(original_path)

    settings = get_settings(IMAGE_PROCESS_COPY_EXIF_TAGS=copy_tags)

    transform_params = []
    image_name = image_path.name
    destination_path = tmp_path / image_name

    process_image(
        (str(image_path), str(destination_path), transform_params),
        settings,
    )

    result = Image.open(destination_path)

    # The output should be the same size as the original (not the rotated
    # source), because ImageOps.exif_transpose() should correct the
    # orientation before saving.
    assert result.size == original.size


def test_try_open_image():
    for test_image in FILE_FORMAT_TEST_IMAGES:
        assert try_open_image(test_image)

    with pytest.raises(FileNotFoundError):
        try_open_image("image/that/does/not/exist.png")

    with pytest.raises(UnidentifiedImageError):
        assert not try_open_image(TEST_DATA.joinpath("folded_puzzle.png"))
        assert not try_open_image(TEST_DATA.joinpath("minimal.svg"))

    img_path = "https://upload.wikimedia.org/wikipedia/commons/3/34/Exemple.png"
    settings = get_settings(IMAGE_PROCESS_DIR="derivatives")
    path = compute_paths(img_path, settings, derivative="thumb")
    with pytest.raises(FileNotFoundError):
        assert not try_open_image(path.source)


@pytest.mark.parametrize(
    "orig_tag, new_tag, setting_overrides",
    [
        (
            '<img class="image-process-crop" src="/tmp/test.jpg" />',
            '<img class="image-process-crop" height="384" '
            'src="/tmp/derivatives/crop/test.jpg" width="512"/>',
            [  # Default settings.
                {},
                {"IMAGE_PROCESS_ADD_CLASS": True},
                {"IMAGE_PROCESS_CLASS_PREFIX": "image-process-"},
                {
                    "IMAGE_PROCESS_ADD_CLASS": True,
                    "IMAGE_PROCESS_CLASS_PREFIX": "image-process-",
                },
            ],
        ),
        (
            '<img class="image-process-crop" src="/tmp/test.jpg" />',
            '<img class="custom-prefix-crop" height="384" '
            'src="/tmp/derivatives/crop/test.jpg" width="512"/>',
            [  # Custom class prefix.
                {"IMAGE_PROCESS_CLASS_PREFIX": "custom-prefix-"},
                {
                    "IMAGE_PROCESS_ADD_CLASS": True,
                    "IMAGE_PROCESS_CLASS_PREFIX": "custom-prefix-",
                },
            ],
        ),
        (
            '<img class="image-process-crop" src="/tmp/test.jpg" />',
            '<img class="crop" height="384" src="/tmp/derivatives/crop/test.jpg" '
            'width="512"/>',
            [  # Special case: empty string as class prefix.
                {"IMAGE_PROCESS_CLASS_PREFIX": ""},
            ],
        ),
        (
            '<img class="image-process-crop" src="/tmp/test.jpg" />',
            '<img height="384" src="/tmp/derivatives/crop/test.jpg" width="512"/>',
            [  # No class added.
                {"IMAGE_PROCESS_ADD_CLASS": False},
                {"IMAGE_PROCESS_ADD_CLASS": False, "IMAGE_PROCESS_CLASS_PREFIX": ""},
            ],
        ),
    ],
)
def test_class_settings(mocker, orig_tag, new_tag, setting_overrides):
    """Test the IMAGE_PROCESS_ADD_CLASS and IMAGE_PROCESS_CLASS_PREFIX settings."""
    # Silence image transforms.
    process = mocker.patch("pelican.plugins.image_process.image_process.process_image")
    process.return_value = (512, 384)

    for override in setting_overrides:
        settings = get_settings(**override)
        assert harvest_images_in_fragment(orig_tag, settings) == new_tag


@pytest.mark.parametrize(
    "orig_metadata, new_metadata, setting_overrides, should_process, transform_id, "
    "expected_output_path",
    [
        (
            {"title": "Test Article"},
            {"title": "Test Article"},
            {"IMAGE_PROCESS_METADATA": {"og_image": "crop"}},
            False,
            None,
            None,
        ),
        (
            {"og_image": "/photos/test-image.jpg"},
            {
                "og_image": "https://www.example.com/photos/derivatives/crop/test-image.jpg",
                "image_process_original_metadata": {
                    "og_image": "/photos/test-image.jpg"
                },
            },
            {"IMAGE_PROCESS_METADATA": {"og_image": "crop"}},
            True,
            "crop",
            "photos/derivatives/crop/test-image.jpg",
        ),
        (
            {"og_image": "{resize}/photos/test-image.jpg"},
            {
                "og_image": "https://www.example.com/photos/derivatives/resize/test-image.jpg",
                "image_process_original_metadata": {
                    "og_image": "/photos/test-image.jpg"
                },
            },
            {"IMAGE_PROCESS_METADATA": {"og_image": "crop"}},
            True,
            "resize",
            "photos/derivatives/resize/test-image.jpg",
        ),
        # Ignore Pelican special linking directives like {static} and {attach}.
        (
            {"og_image": "{static}/photos/test-image.jpg"},
            {"og_image": "{static}/photos/test-image.jpg"},
            {"IMAGE_PROCESS_METADATA": {"og_image": "crop"}},
            False,
            None,
            None,
        ),
    ],
)
def test_process_metadata_image(  # noqa: PLR0913
    mocker,
    orig_metadata,
    new_metadata,
    setting_overrides,
    should_process,
    transform_id,
    expected_output_path,
):
    # Silence image transforms.
    process = mocker.patch("pelican.plugins.image_process.image_process.process_image")

    settings = get_settings(**setting_overrides)

    fake_generator = mocker.MagicMock()
    fake_generator.context = settings
    processed_metadata = orig_metadata.copy()
    process_metadata(fake_generator, processed_metadata)

    assert processed_metadata == new_metadata

    if should_process:
        path = orig_metadata["og_image"]
        if path.startswith("{") and "}" in path:
            path = path.split("}", 1)[1].lstrip()

        process.assert_called_once_with(
            (
                os.path.join(settings["PATH"], path[1:]),
                os.path.join(settings["OUTPUT_PATH"], expected_output_path),
                SINGLE_TRANSFORMS[transform_id],
            ),
            settings,
        )

        assert processed_metadata["image_process_original_metadata"]["og_image"] == path


def generate_test_images():
    settings = get_settings()
    image_count = 0

    for jpg_image_path in FORMAT_TEST_IMAGES_JPG:
        if not jpg_image_path.exists():
            png_path = jpg_image_path.with_suffix(".png")
            if png_path.exists():
                img = Image.open(png_path).convert("RGB")
                img.save(jpg_image_path, "JPEG", quality=85)

    all_transforms = {**SINGLE_TRANSFORMS, **FORMAT_TRANSFORMS}

    for image_path in TRANSFORM_TEST_IMAGES:
        for transform_id, transform_config in all_transforms.items():
            if isinstance(transform_config, list):
                ops = transform_config
                output_format = None
            else:
                ops = transform_config.get("ops", [])
                output_format = transform_config.get("output-format")

            if output_format:
                dest_filename = get_target_filename(image_path.name, output_format)
            else:
                dest_filename = image_path.name

            destination_path = str(
                TRANSFORM_RESULTS.joinpath(transform_id, dest_filename)
            )
            process_image(
                (
                    str(image_path),
                    destination_path,
                    ops,
                ),
                settings,
            )
            image_count += 1

            # Check the size of the transformed image.
            base_transform_id = transform_id.replace("_webp", "").replace("_avif", "")
            expected_size = EXPECTED_SIZES.get(base_transform_id)
            transformed = Image.open(destination_path)
            assert expected_size is None or expected_size == transformed.size
            # Check the format of the transformed image (if specified).
            if output_format:
                assert transformed.format.upper() == output_format.upper()

    print(f"{image_count} test images generated!")  # noqa: T201
