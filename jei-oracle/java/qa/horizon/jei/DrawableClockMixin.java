package qa.horizon.jei.mixin;

import net.minecraft.Util;
import net.minecraft.client.gui.Gui;
import net.minecraft.world.level.Level;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;
import qa.horizon.jei.DrawableCapture;

// Reference frames fix Minecraft's clocks only while JEI draws an animated drawable.
@Mixin(Util.class)
abstract class DrawableClockMixin {
    @Inject(method = "getMillis()J", at = @At("HEAD"), cancellable = true, remap = false)
    private static void millis(CallbackInfoReturnable<Long> ci) {
        Long tick = DrawableCapture.referenceTick();
        if (tick != null) ci.setReturnValue(tick * 50L);
    }
}

@Mixin(Gui.class)
abstract class DrawableGuiTicksMixin {
    @Inject(method = "getGuiTicks()I", at = @At("HEAD"), cancellable = true, remap = false)
    private void ticks(CallbackInfoReturnable<Integer> ci) {
        Long tick = DrawableCapture.referenceTick();
        if (tick != null) ci.setReturnValue(tick.intValue());
    }
}

@Mixin(Level.class)
abstract class DrawableLevelTicksMixin {
    @Inject(method = "getGameTime()J", at = @At("HEAD"), cancellable = true, remap = false)
    private void ticks(CallbackInfoReturnable<Long> ci) {
        Long tick = DrawableCapture.referenceTick();
        if (tick != null) ci.setReturnValue(tick);
    }
}
