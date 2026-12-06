package qa.horizon.jei;

import mezz.jei.api.IModPlugin;
import mezz.jei.api.JeiPlugin;
import mezz.jei.api.runtime.IJeiRuntime;
import net.minecraft.resources.ResourceLocation;

@JeiPlugin
public final class ProbePlugin implements IModPlugin {
    @Override
    public ResourceLocation getPluginUid() {
        return ResourceLocation.fromNamespaceAndPath("horizon_jei_probe", "oracle");
    }

    @Override
    public void onRuntimeAvailable(IJeiRuntime runtime) {
        JeiProbe.runtime = runtime;
    }

    @Override
    public void onRuntimeUnavailable() {
        JeiProbe.runtime = null;
    }
}
