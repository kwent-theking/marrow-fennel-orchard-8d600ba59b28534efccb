package qa.horizon.jei.mixin;

import net.minecraft.world.level.block.state.BlockState;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Coerce;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;
import qa.horizon.jei.SceneCapture;

@Mixin(targets = "net.createmod.catnip.gui.element.GuiGameElement", remap = false)
abstract class GuiGameElementMixin {
    private static final String BUILDER =
        "Lnet/createmod/catnip/gui/element/GuiGameElement$GuiRenderBuilder;";

    @Inject(method = "of(Lnet/minecraft/world/level/block/state/BlockState;)" + BUILDER, at = @At("RETURN"))
    private static void block(BlockState state, CallbackInfoReturnable<Object> cir) {
        SceneCapture.block(cir.getReturnValue(), state);
    }

    @Inject(method = "of(Ldev/engine_room/flywheel/lib/model/baked/PartialModel;)" + BUILDER, at = @At("RETURN"))
    private static void partial(@Coerce Object partial, CallbackInfoReturnable<Object> cir) {
        SceneCapture.partial(cir.getReturnValue(), partial);
    }
}
