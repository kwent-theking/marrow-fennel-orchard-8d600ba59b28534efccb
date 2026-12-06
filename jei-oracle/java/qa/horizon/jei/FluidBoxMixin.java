package qa.horizon.jei.mixin;

import com.llamalad7.mixinextras.injector.wrapoperation.Operation;
import com.llamalad7.mixinextras.injector.wrapoperation.WrapOperation;
import com.mojang.blaze3d.vertex.PoseStack;
import net.minecraft.client.renderer.MultiBufferSource;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Coerce;
import qa.horizon.jei.SceneCapture;

/** Both animations call FluidRenderHelper.renderFluidBox directly from draw(GuiGraphics, int, int). */
@Mixin(targets = {
    "com.simibubi.create.compat.jei.category.animations.AnimatedSpout",
    "com.simibubi.create.compat.jei.category.animations.AnimatedItemDrain"}, remap = false)
abstract class FluidBoxMixin {
    @WrapOperation(method = "draw(Lnet/minecraft/client/gui/GuiGraphics;II)V", at = @At(value = "INVOKE",
        target = "Lnet/createmod/catnip/render/FluidRenderHelper;renderFluidBox("
            + "Ljava/lang/Object;FFFFFFLnet/minecraft/client/renderer/MultiBufferSource;"
            + "Lcom/mojang/blaze3d/vertex/PoseStack;IZZ)V"))
    private void fluidBox(@Coerce Object helper, Object stack, float x0, float y0, float z0, float x1, float y1,
                          float z1, MultiBufferSource buffer, PoseStack pose, int light, boolean bottom,
                          boolean invertGases, Operation<Void> original) {
        if (!SceneCapture.fluidBox(stack, new float[] {x0, y0, z0, x1, y1, z1}, pose.last().pose())) {
            original.call(helper, stack, x0, y0, z0, x1, y1, z1, buffer, pose, light, bottom, invertGases);
        }
    }
}
