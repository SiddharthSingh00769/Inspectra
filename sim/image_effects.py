
import cv2
import numpy as np


class ImageEffects:

    def __init__(
        self,
        noise_std=3.0,
        blur_kernel=3,
        max_rotation_deg=2.0,
        seed=None
    ):

        self.noise_std = noise_std
        self.blur_kernel = blur_kernel
        self.max_rotation_deg = max_rotation_deg

        self.rng = np.random.default_rng(seed)

    def add_noise(self, image):

        noise = self.rng.normal(
            0,
            self.noise_std,
            image.shape
        )

        noisy_image = (
            image.astype(np.float32) + noise
        )

        noisy_image = np.clip(
            noisy_image,
            0,
            255
        )

        return noisy_image.astype(np.uint8)

    def add_blur(self, image):

        if self.blur_kernel <= 1:
            return image.copy()

        return cv2.GaussianBlur(
            image,
            (
                self.blur_kernel,
                self.blur_kernel
            ),
            0
        )

    def add_rotation(self, image, angle):

        height, width = image.shape[:2]

        center = (
            width / 2,
            height / 2
        )

        matrix = cv2.getRotationMatrix2D(
            center,
            angle,
            1.0
        )

        rotated = cv2.warpAffine(
            image,
            matrix,
            (width, height),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=(0, 0, 0)
        )

        return rotated

    def apply(self, image, angle=None):

        if angle is None:

            angle = float(
                self.rng.uniform(
                    -self.max_rotation_deg,
                    self.max_rotation_deg
                )
            )

        processed = image.copy()

        processed = self.add_rotation(
            processed,
            angle
        )

        processed = self.add_blur(
            processed
        )

        processed = self.add_noise(
            processed
        )

        metadata = {
            "rotation_deg": round(angle, 4),
            "noise_std": self.noise_std,
            "blur_kernel": self.blur_kernel
        }

        return processed, metadata


# Independent image effects test
if __name__ == "__main__":

    from sim.config import OUTPUT_DIR

    input_path = (
        OUTPUT_DIR
        / "captures"
        / "region_01.png"
    )

    image = cv2.imread(
        str(input_path)
    )

    if image is None:

        raise FileNotFoundError(
            f"Cannot load {input_path}"
        )

    effects = ImageEffects(
        noise_std=3.0,
        blur_kernel=3,
        max_rotation_deg=2.0,
        seed=42
    )

    output_dir = (
        OUTPUT_DIR / "effects_test"
    )

    output_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    noisy = effects.add_noise(image)

    blurred = effects.add_blur(image)

    rotated = effects.add_rotation(
        image,
        2.0
    )

    combined, metadata = effects.apply(
        image
    )

    images = {
        "01_original.png": image,
        "02_noise.png": noisy,
        "03_blur.png": blurred,
        "04_rotation.png": rotated,
        "05_combined.png": combined
    }

    for filename, result in images.items():

        output_path = output_dir / filename

        saved = cv2.imwrite(
            str(output_path),
            result
        )

        if not saved:

            raise IOError(
                f"Cannot save {output_path}"
            )

        assert result.shape == image.shape

        assert result.dtype == np.uint8

    assert not np.array_equal(
        image,
        combined
    )

    assert abs(
        metadata["rotation_deg"]
    ) <= effects.max_rotation_deg

    print("INSPECTRA Image Effects Test")
    print("-----------------------------")

    print(
        f"Original image shape: {image.shape}"
    )

    print(
        f"Processed image shape: {combined.shape}"
    )

    print(
        f"Rotation: "
        f"{metadata['rotation_deg']:.4f} degrees"
    )

    print(
        f"Noise standard deviation: "
        f"{metadata['noise_std']}"
    )

    print(
        f"Blur kernel: "
        f"{metadata['blur_kernel']}"
    )

    print(
        f"Images saved to: {output_dir}"
    )

    print("-----------------------------")
    print("Image effects test passed!")
