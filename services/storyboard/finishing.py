"""Complete extraction after persistence; auxiliary work is always user initiated."""
from models.ai_task import AiTask


async def finish_saved_storyboard(execution, scenes):
    # Model choices and continuity settings do not authorize paid post-processing.
    # Optimization and episode direction have separate explicit UI actions.
    await execution.before_request()
    ids = [scene.id for scene in scenes]
    result = {'phase': 'storyboard_ready', 'scene_ids': ids, 'saved_count': len(ids),
              'total': len(ids), 'optimized_count': 0, 'optimized_scene_ids': [],
              'warnings': [], 'direction_pending': False, 'post_processing': 'manual'}
    await AiTask.filter(id=execution.params['task_id'], status=2).update(
        stage='storyboard_ready', progress=100, response_data=result)
    return result
