"""A completely clean file with no AI traces."""

import math

def calculate_area(radius):
    return math.pi * radius ** 2

def main():
    r = 5.0
    area = calculate_area(r)
    print(f"Area: {area:.2f}")

if __name__ == "__main__":
    main()
