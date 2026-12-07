package qa.horizon.jei.mixin;

import mezz.jei.common.util.TickTimer;
import org.spongepowered.asm.mixin.Final;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Pseudo;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;
import qa.horizon.jei.DrawableCapture;

// Pin JEI's wall-clock TickTimer to the reference tick while capturing animated drawables.
@Pseudo
@Mixin(targets = "mezz.jei.common.util.TickTimer", remap = false)
abstract class TickTimerMixin {
    @Shadow @Final private int msPerCycle;
    @Shadow @Final private int maxValue;
    @Shadow @Final private boolean countDown;

    @Inject(method = "getValue()I", at = @At("HEAD"), cancellable = true, remap = false)
    private void referenceValue(CallbackInfoReturnable<Integer> ci) {
        Long tick = DrawableCapture.referenceTick();
        if (tick != null) {
            ci.setReturnValue(TickTimer.getValue(0L, tick * 50L, maxValue, msPerCycle, countDown));
        }
    }
}
