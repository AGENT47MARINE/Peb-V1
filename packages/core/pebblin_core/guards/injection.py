from pebblin_core.guards.classifier import BinaryClassifier

INJECTION_THRESHOLD = 0.9


class InjectionClassifier(BinaryClassifier):
    model_id = "protectai/deberta-v3-base-prompt-injection-v2"
