export interface Board {
  board_id: string;
  board_name: string;
  width_mm: number;
  height_mm: number;
  status: "active" | "inactive";
  reference_image?: string;
}