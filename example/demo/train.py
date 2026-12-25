"""Fit y = 3x to one sample using gradient descent."""

import argparse

from .model import train_step


def train(steps):
    weight = 0.0
    x, target = 2.0, 6.0
    for step in range(1, steps + 1):
        weight = train_step(x, target, weight)
        print(f"step={step} weight={weight}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--steps", type=int, default=3)
    train(parser.parse_args().steps)
