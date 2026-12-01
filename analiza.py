import sys

def compare_images(file1, file2, block_size):
    changed_blocks = 0
    total_changed_bytes = 0
    total_blocks = 0

    with open(file1, 'rb') as f1, open(file2, 'rb') as f2:
        while True:
            b1 = f1.read(block_size)
            b2 = f2.read(block_size)
            if not b1 or not b2:
                break
            total_blocks += 1
            if b1 != b2:
                changed_blocks += 1
                diff_bytes = sum(1 for x, y in zip(b1, b2) if x != y)
                total_changed_bytes += diff_bytes

    avg_bytes = total_changed_bytes / changed_blocks if changed_blocks else 0
    print(f"Rozmiar bloku: {block_size} B")
    print(f"  Zmienione bloki: {changed_blocks} / {total_blocks}")
    print(f"  Łącznie zmienionych bajtów: {total_changed_bytes}")
    print(f"  Średnio zmienionych bajtów w zmienionym bloku: {avg_bytes:.2f} B ({(avg_bytes/block_size)*100:.1f}%)\n")

if __name__ == "__main__":
    print(f"=== Porównanie: {sys.argv[1]} vs {sys.argv[2]} ===")
    for size in [512, 4096, 8192]:
        compare_images(sys.argv[1], sys.argv[2], size)
