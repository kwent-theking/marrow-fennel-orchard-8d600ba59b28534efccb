package qa.horizon.jei.mixin;

import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;
import qa.horizon.jei.SceneCapture;

@Mixin(targets = "net.createmod.catnip.animation.AnimationTickHolder", remap = false)
abstract class AnimationTickMixin {
    @Inject(method = "getRenderTime()F", at = @At("HEAD"), cancellable = true)
    private static void freezeCapture(CallbackInfoReturnable<Float> cir) {
        Float tick = SceneCapture.fixedTick();
        if (tick != null) cir.setReturnValue(tick);
    }
}
