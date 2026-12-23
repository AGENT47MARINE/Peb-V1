from pebblin_core.guards.classifier import BinaryClassifier

TOXICITY_THRESHOLD = 0.5


class ToxicityClassifier(BinaryClassifier):
    model_id = "ibm-granite/granite-guardian-hap-38m"
