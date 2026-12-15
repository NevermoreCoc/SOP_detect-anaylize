"""Progress of a platform background job, written by the job's own process.

The platform starts each job step with SOP_JOB_PROGRESS pointing at a JSON
file; scripts call report() and the job page shows the fields. Outside a
job the variable is unset and every call does nothing, so the scripts keep
working from the command line unchanged.
"""
import json
import os
import time
from pathlib import Path

ENV = 'SOP_JOB_PROGRESS'


def _path():
    value = os.environ.get(ENV)
    return Path(value) if value else None


def read(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def report(**fields):
    """Merge fields into the progress file (fraction 0-1, stage, message, history...)."""
    path = _path()
    if path is None:
        return
    data = {**read(path), **fields, 'updatedAt': round(time.time(), 3)}
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8', newline='\n')
    tmp.replace(path)


def _number(value):
    try:
        return round(float(value), 5)
    except (TypeError, ValueError):
        return None


def epoch_record(epoch, metrics, losses):
    """One history row: the epoch (1-based) plus numeric validation metrics and training losses."""
    row = {'epoch': epoch}
    for source in (losses or {}, metrics or {}):
        for key, value in source.items():
            number = _number(value)
            if number is not None:
                row[key] = number
    return row


def attach_training(model, epochs):
    """Report each finished Ultralytics epoch (losses and validation metrics) while a job trains `model`."""
    if _path() is None:
        return
    history = []
    report(stage='训练', fraction=0.0, epochs=epochs, history=history)

    def on_fit_epoch_end(trainer):
        try:
            losses = trainer.label_loss_items(trainer.tloss, prefix='train')
        except Exception:  # noqa: BLE001 - progress must never stop training
            losses = {}
        epoch = trainer.epoch + 1
        row = epoch_record(epoch, getattr(trainer, 'metrics', {}), losses)
        if epoch > epochs or any(r['epoch'] == epoch for r in history):
            # Ultralytics validates the final weights once more after the last epoch: not another epoch.
            report(final={k: v for k, v in row.items() if k.startswith('metrics/')}, fraction=1.0, message='最终验证完成')
            return
        history.append(row)
        report(fraction=min(epoch / max(epochs, 1), 1.0), epoch=epoch, history=history, message=f'第 {epoch}/{epochs} 轮')

    model.add_callback('on_fit_epoch_end', on_fit_epoch_end)
