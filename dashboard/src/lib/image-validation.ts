export const ACCEPTED_EXTENSIONS = [".jpg", ".jpeg", ".png", ".webp"];
export const MAX_FILE_SIZE = 15 * 1024 * 1024;

/** Validate the image type and size before sending it to the backend. */
export function validateImageFile(file: File): string | null {
  const name = file.name.toLowerCase();
  if (!ACCEPTED_EXTENSIONS.some((ext) => name.endsWith(ext))) {
    return "Use a JPG, PNG or WEBP image.";
  }
  if (file.size > MAX_FILE_SIZE) {
    return "Image must be 15 MB or smaller.";
  }
  return null;
}
