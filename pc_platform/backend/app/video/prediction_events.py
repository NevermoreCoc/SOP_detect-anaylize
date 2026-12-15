"""Convert every sampled prediction state into contiguous time intervals."""
from app.analysis.sop_analysis import Event


def to_events(predictions, source_video, duration_s):
    events = []
    for idx, prediction in enumerate(predictions):
        start = prediction['timestamp_s']
        end = predictions[idx + 1]['timestamp_s'] if idx + 1 < len(predictions) else duration_s
        if end <= start:
            raise ValueError('预测时间必须严格递增，视频结束时间必须晚于最后一次采样。')
        event = Event(source_video, start, end, prediction['label'], prediction['confidence'], prediction['status'])
        if events and events[-1].label == event.label and events[-1].status == event.status:
            previous = events.pop()
            scores = [score for score in (previous.confidence, event.confidence) if score is not None]
            events.append(Event(source_video, previous.start_s, end, event.label,
                                min(scores) if scores else None, event.status))
        else:
            events.append(event)
    return events
