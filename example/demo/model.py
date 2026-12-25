def predict(x, weight):
    return x * weight


def train_step(x, target, weight):
    prediction = predict(x, weight)
    error = prediction - target
    gradient = error * x
    return weight - 0.125 * gradient
